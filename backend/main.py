"""TaskFlow 1.0: personal and small-team task management API."""
from contextlib import contextmanager, asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time

import jwt
from fastapi import Depends, FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator

DATA = Path(os.getenv('TASKFLOW_DATA', Path(__file__).parent / 'data'))
DATA.mkdir(parents=True, exist_ok=True)
DB = DATA / 'taskflow.db'
secret_file = DATA / '.jwt-secret'
if not os.getenv('JWT_SECRET') and not secret_file.exists():
    try:
        with secret_file.open('x') as f:
            f.write(secrets.token_urlsafe(48))
    except FileExistsError:
        pass
SECRET = os.getenv('JWT_SECRET') or secret_file.read_text().strip()
STATUSES = ('Новая', 'В работе', 'Выполнена')
PRIORITIES = ('Низкий', 'Средний', 'Высокий')

@contextmanager
def db():
    conn = sqlite3.connect(DB, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

def init_db():
    with db() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE, display_name TEXT NOT NULL, password_hash TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(jti TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', color TEXT NOT NULL, owner_id INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS members(project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE, user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, PRIMARY KEY(project_id,user_id));
        CREATE TABLE IF NOT EXISTS invitations(id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, invited_by INTEGER NOT NULL REFERENCES users(id), status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL, UNIQUE(project_id,user_id));
        CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, priority TEXT NOT NULL, deadline TEXT, project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE, creator_id INTEGER NOT NULL REFERENCES users(id), assignee_id INTEGER REFERENCES users(id), labels TEXT NOT NULL DEFAULT '[]', checklist TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT);
        CREATE TABLE IF NOT EXISTS comments(id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE, author_id INTEGER NOT NULL REFERENCES users(id), body TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS subscriptions(task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE, user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, PRIMARY KEY(task_id,user_id));
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id), text TEXT NOT NULL, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS notifications(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE, project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE, kind TEXT NOT NULL, text TEXT NOT NULL, dedup TEXT UNIQUE, read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS time_entries(id INTEGER PRIMARY KEY, task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id), started_at INTEGER NOT NULL, stopped_at INTEGER);
        CREATE UNIQUE INDEX IF NOT EXISTS one_timer_per_user ON time_entries(user_id) WHERE stopped_at IS NULL;
        CREATE INDEX IF NOT EXISTS task_project ON tasks(project_id);
        CREATE INDEX IF NOT EXISTS task_assignee ON tasks(assignee_id);
        CREATE INDEX IF NOT EXISTS notification_user ON notifications(user_id,read);
        ''')

def now(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
def today(): return datetime.now(timezone.utc).date()
def notify(c, uid, text, kind, tid=None, pid=None, dedup=None):
    c.execute('INSERT OR IGNORE INTO notifications(user_id,task_id,project_id,kind,text,dedup,created_at) VALUES(?,?,?,?,?,?,?)', (uid,tid,pid,kind,text,dedup,now()))

def deadline_notifications():
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        for t in c.execute("SELECT * FROM tasks WHERE deadline IS NOT NULL AND status!='Выполнена'").fetchall():
            due=date.fromisoformat(t['deadline']); days=(due-today()).days
            if days > 1: continue
            uid=t['assignee_id'] or t['creator_id']
            if t['project_id'] and not c.execute('SELECT 1 FROM members WHERE project_id=? AND user_id=?',(t['project_id'],uid)).fetchone():
                uid=c.execute('SELECT owner_id FROM projects WHERE id=?',(t['project_id'],)).fetchone()[0]
            kind='overdue' if days<0 else 'deadline'
            text=('Просрочена: ' if days<0 else 'Приближается срок: ')+t['title']
            notify(c,uid,text,kind,t['id'],t['project_id'],f"{kind}:{t['id']}:{uid}:{due}")

async def reminders():
    while True:
        await asyncio.to_thread(deadline_notifications)
        await asyncio.sleep(60)

@asynccontextmanager
async def lifespan(app):
    init_db()
    worker=asyncio.create_task(reminders())
    yield
    worker.cancel()
    try: await worker
    except asyncio.CancelledError: pass

app=FastAPI(title='TaskFlow API', version='1.0.0', lifespan=lifespan, description='Личные и командные задачи, проекты, комментарии, уведомления и аналитика.')
app.add_middleware(CORSMiddleware,allow_origins=os.getenv('CORS_ORIGINS','http://localhost:3001,http://127.0.0.1:3001').split(','),allow_methods=['*'],allow_headers=['*'])
security=HTTPBearer(auto_error=False)

def current_user(credentials: HTTPAuthorizationCredentials|None=Depends(security)):
    if not credentials: raise HTTPException(401,'Войдите в аккаунт')
    try:
        p=jwt.decode(credentials.credentials,SECRET,algorithms=['HS256'],options={'require':['exp','sub','jti']})
        with db() as c:
            row=c.execute('SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id WHERE u.id=? AND s.jti=? AND s.expires>?',(int(p['sub']),p['jti'],int(time.time()))).fetchone()
        if not row: raise ValueError()
        return dict(row)
    except (jwt.InvalidTokenError,ValueError,KeyError): raise HTTPException(401,'Сессия истекла. Войдите снова')

def public_user(u): return {k:u[k] for k in ('id','username','display_name')}
def hash_password(p):
    salt=secrets.token_bytes(16)
    return base64.b64encode(salt+hashlib.pbkdf2_hmac('sha256',p.encode(),salt,600000)).decode()
def check_password(p,stored):
    raw=base64.b64decode(stored)
    return hmac.compare_digest(raw[16:],hashlib.pbkdf2_hmac('sha256',p.encode(),raw[:16],600000))
def session(c,u):
    jti=secrets.token_urlsafe(24); exp=int(time.time())+60*60*24
    c.execute('DELETE FROM sessions WHERE expires<?',(int(time.time()),))
    c.execute('INSERT INTO sessions VALUES(?,?,?)',(jti,u['id'],exp))
    return {'access_token':jwt.encode({'sub':str(u['id']),'jti':jti,'exp':exp},SECRET,algorithm='HS256'),'token_type':'bearer','user':public_user(u)}

class Model(BaseModel): model_config=ConfigDict(extra='forbid')
class Credentials(Model):
    username:str=Field(min_length=3,max_length=40,pattern=r'^[a-zA-Z0-9_.-]+$')
    password:str=Field(min_length=8,max_length=128)
class Register(Credentials):
    display_name:str=Field(min_length=1,max_length=60)
    @field_validator('display_name')
    @classmethod
    def nonblank(cls,v):
        if not v.strip(): raise ValueError('Укажите имя')
        return v.strip()
class ProjectIn(Model):
    name:str=Field(min_length=1,max_length=80)
    description:str=Field(default='',max_length=1000)
    color:str=Field(default='#7560d4',pattern=r'^#[0-9a-fA-F]{6}$')
    @field_validator('name')
    @classmethod
    def nonblank(cls,v):
        if not v.strip(): raise ValueError('Введите название')
        return v.strip()
class ChecklistItem(Model):
    text:str=Field(min_length=1,max_length=200)
    done:bool=False
class TaskIn(Model):
    title:str=Field(min_length=1,max_length=160)
    description:str=Field(default='',max_length=5000)
    status:Literal['Новая','В работе','Выполнена']='Новая'
    priority:Literal['Низкий','Средний','Высокий']='Средний'
    deadline:date|None=None
    project_id:int|None=None
    assignee_id:int|None=None
    labels:list[str]=Field(default_factory=list,max_length=10)
    checklist:list[ChecklistItem]=Field(default_factory=list,max_length=50)
    @field_validator('title')
    @classmethod
    def title_not_blank(cls,v):
        if not v.strip(): raise ValueError('Введите название задачи')
        return v.strip()
    @field_validator('labels')
    @classmethod
    def label_length(cls,v):
        if any(not x.strip() or len(x)>30 for x in v): raise ValueError('Метка должна содержать от 1 до 30 символов')
        return list(dict.fromkeys(x.strip() for x in v))
class StatusIn(Model): status:Literal['Новая','В работе','Выполнена']
class CommentIn(Model):
    body:str=Field(min_length=1,max_length=3000)
    @field_validator('body')
    @classmethod
    def nonblank(cls,v):
        if not v.strip(): raise ValueError('Комментарий не может быть пустым')
        return v.strip()
class InviteIn(Model): username:str=Field(min_length=3,max_length=40)
class Decision(Model): accept:bool

def project_access(c,pid,uid,owner=False):
    p=c.execute('SELECT p.* FROM projects p JOIN members m ON p.id=m.project_id WHERE p.id=? AND m.user_id=?',(pid,uid)).fetchone()
    if not p: raise HTTPException(404,'Проект не найден')
    if owner and p['owner_id']!=uid: raise HTTPException(403,'Это действие доступно владельцу проекта')
    return p
def task_access(c,tid,uid):
    t=c.execute('SELECT * FROM tasks WHERE id=?',(tid,)).fetchone()
    if not t: raise HTTPException(404,'Задача не найдена')
    if t['project_id']: project_access(c,t['project_id'],uid)
    elif t['creator_id']!=uid: raise HTTPException(404,'Задача не найдена')
    return t
def visible_tasks(c,uid):
    return c.execute('SELECT * FROM tasks WHERE (project_id IS NULL AND creator_id=?) OR project_id IN (SELECT project_id FROM members WHERE user_id=?) ORDER BY id DESC',(uid,uid)).fetchall()
def task_json(c,t,uid):
    d=dict(t);d['labels']=json.loads(d['labels']);d['checklist']=json.loads(d['checklist'])
    assignee=c.execute('SELECT id,username,display_name FROM users WHERE id=?',(d['assignee_id'],)).fetchone()
    d['assignee']=dict(assignee) if assignee else None
    d['comment_count']=c.execute('SELECT COUNT(*) FROM comments WHERE task_id=?',(d['id'],)).fetchone()[0]
    d['subscribed']=bool(c.execute('SELECT 1 FROM subscriptions WHERE task_id=? AND user_id=?',(d['id'],uid)).fetchone())
    d['overdue']=bool(d['deadline'] and d['deadline']<today().isoformat() and d['status']!='Выполнена')
    d['seconds']=c.execute('SELECT COALESCE(SUM(COALESCE(stopped_at,?)-started_at),0) FROM time_entries WHERE task_id=?',(int(time.time()),d['id'])).fetchone()[0]
    d['timer_started']=c.execute('SELECT started_at FROM time_entries WHERE task_id=? AND user_id=? AND stopped_at IS NULL',(d['id'],uid)).fetchone()
    d['timer_started']=d['timer_started'][0] if d['timer_started'] else None
    return d
def recipients(c,t):
    ids={t['creator_id'],t['assignee_id']}
    ids.update(r[0] for r in c.execute('SELECT user_id FROM subscriptions WHERE task_id=?',(t['id'],)))
    ids.discard(None)
    if t['project_id']:
        allowed={r[0] for r in c.execute('SELECT user_id FROM members WHERE project_id=?',(t['project_id'],))}
        ids &= allowed
    return ids
def event(c,tid,uid,text): c.execute('INSERT INTO events(task_id,user_id,text,created_at) VALUES(?,?,?,?)',(tid,uid,text,now()))

@app.get('/api/health')
def health(): return {'status':'ok','version':'1.0.0'}
@app.post('/api/register',status_code=201)
def register(data:Register):
    with db() as c:
        try:
            uid=c.execute('INSERT INTO users(username,display_name,password_hash,created_at) VALUES(?,?,?,?)',(data.username,data.display_name,hash_password(data.password),now())).lastrowid
        except sqlite3.IntegrityError: raise HTTPException(409,'Этот логин уже занят')
        return session(c,c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone())
@app.post('/api/login')
def login(data:Credentials):
    with db() as c:
        u=c.execute('SELECT * FROM users WHERE username=?',(data.username,)).fetchone()
        if not u or not check_password(data.password,u['password_hash']): raise HTTPException(401,'Неверный логин или пароль')
        return session(c,u)
@app.post('/api/logout')
def logout(u=Depends(current_user),credentials=Depends(security)):
    p=jwt.decode(credentials.credentials,SECRET,algorithms=['HS256'])
    with db() as c: c.execute('DELETE FROM sessions WHERE jti=?',(p['jti'],))
    return {'ok':True}
@app.get('/api/me')
def me(u=Depends(current_user)): return public_user(u)

@app.get('/api/projects')
def projects(u=Depends(current_user)):
    with db() as c:
        rows=c.execute('SELECT p.* FROM projects p JOIN members m ON m.project_id=p.id WHERE m.user_id=? ORDER BY p.id',(u['id'],)).fetchall()
        result=[]
        for row in rows:
            d=dict(row)
            d['members']=[dict(x) for x in c.execute('SELECT u.id,u.username,u.display_name FROM users u JOIN members m ON m.user_id=u.id WHERE m.project_id=?',(d['id'],))]
            result.append(d)
        return result
@app.post('/api/projects',status_code=201)
def create_project(data:ProjectIn,u=Depends(current_user)):
    with db() as c:
        pid=c.execute('INSERT INTO projects(name,description,color,owner_id,created_at) VALUES(?,?,?,?,?)',(data.name,data.description,data.color,u['id'],now())).lastrowid
        c.execute('INSERT INTO members VALUES(?,?)',(pid,u['id']))
        return {'id':pid}
@app.put('/api/projects/{pid}')
def edit_project(pid:int,data:ProjectIn,u=Depends(current_user)):
    with db() as c:
        project_access(c,pid,u['id'],True)
        c.execute('UPDATE projects SET name=?,description=?,color=? WHERE id=?',(data.name,data.description,data.color,pid))
    return {'ok':True}
@app.delete('/api/projects/{pid}')
def delete_project(pid:int,u=Depends(current_user)):
    with db() as c:
        project_access(c,pid,u['id'],True);c.execute('DELETE FROM projects WHERE id=?',(pid,))
    return {'ok':True}
@app.post('/api/projects/{pid}/invitations',status_code=201)
def invite(pid:int,data:InviteIn,u=Depends(current_user)):
    with db() as c:
        p=project_access(c,pid,u['id'],True)
        invited=c.execute('SELECT id FROM users WHERE username=?',(data.username.strip(),)).fetchone()
        if not invited: raise HTTPException(404,'Пользователь с таким логином не зарегистрирован')
        uid=invited['id']
        if c.execute('SELECT 1 FROM members WHERE project_id=? AND user_id=?',(pid,uid)).fetchone(): raise HTTPException(409,'Пользователь уже в проекте')
        if c.execute("SELECT 1 FROM invitations WHERE project_id=? AND user_id=? AND status='pending'",(pid,uid)).fetchone(): raise HTTPException(409,'Приглашение уже отправлено')
        c.execute("INSERT INTO invitations(project_id,user_id,invited_by,created_at) VALUES(?,?,?,?) ON CONFLICT(project_id,user_id) DO UPDATE SET status='pending',invited_by=excluded.invited_by,created_at=excluded.created_at",(pid,uid,u['id'],now()))
        notify(c,uid,f"Приглашение в проект «{p['name']}»",'invitation',pid=pid)
    return {'ok':True}
@app.get('/api/invitations')
def invitations(u=Depends(current_user)):
    with db() as c:
        return [dict(x) for x in c.execute("SELECT i.*,p.name AS project_name,u.display_name AS inviter FROM invitations i JOIN projects p ON p.id=i.project_id JOIN users u ON u.id=i.invited_by WHERE i.user_id=? AND i.status='pending'",(u['id'],))]
@app.post('/api/invitations/{iid}/respond')
def respond(iid:int,data:Decision,u=Depends(current_user)):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute("SELECT * FROM invitations WHERE id=? AND user_id=? AND status='pending'",(iid,u['id'])).fetchone()
        if not row: raise HTTPException(404,'Приглашение не найдено')
        if data.accept:
            if c.execute('SELECT COUNT(*) FROM members WHERE project_id=?',(row['project_id'],)).fetchone()[0]>=10: raise HTTPException(409,'В проекте уже 10 участников')
            c.execute('INSERT OR IGNORE INTO members VALUES(?,?)',(row['project_id'],u['id']))
        c.execute('UPDATE invitations SET status=? WHERE id=?',('accepted' if data.accept else 'declined',iid))
        c.execute("UPDATE notifications SET read=1 WHERE user_id=? AND project_id=? AND kind='invitation'",(u['id'],row['project_id']))
    return {'ok':True}
@app.delete('/api/projects/{pid}/members/{uid}')
def remove_member(pid:int,uid:int,u=Depends(current_user)):
    with db() as c:
        p=project_access(c,pid,u['id'],owner=uid!=u['id'])
        if p['owner_id']==uid: raise HTTPException(400,'Владелец не может покинуть свой проект')
        c.execute('DELETE FROM members WHERE project_id=? AND user_id=?',(pid,uid))
        c.execute('UPDATE tasks SET assignee_id=NULL WHERE project_id=? AND assignee_id=?',(pid,uid))
        c.execute('DELETE FROM subscriptions WHERE user_id=? AND task_id IN (SELECT id FROM tasks WHERE project_id=?)',(uid,pid))
        c.execute('DELETE FROM notifications WHERE user_id=? AND project_id=?',(uid,pid))
        c.execute('UPDATE time_entries SET stopped_at=? WHERE user_id=? AND stopped_at IS NULL AND task_id IN (SELECT id FROM tasks WHERE project_id=?)',(int(time.time()),uid,pid))
    return {'ok':True}

def validate_task(c,data,uid):
    if data.project_id:
        project_access(c,data.project_id,uid)
        if data.assignee_id and not c.execute('SELECT 1 FROM members WHERE project_id=? AND user_id=?',(data.project_id,data.assignee_id)).fetchone(): raise HTTPException(400,'Ответственный должен быть участником проекта')
    else:
        if data.assignee_id not in (None,uid): raise HTTPException(400,'Личную задачу можно назначить только себе')
        data.assignee_id=uid
def task_values(data):
    return (data.title,data.description,data.status,data.priority,data.deadline.isoformat() if data.deadline else None,data.project_id,data.assignee_id,json.dumps(data.labels,ensure_ascii=False),json.dumps([x.model_dump() for x in data.checklist],ensure_ascii=False))
@app.get('/api/tasks')
def tasks(u=Depends(current_user)):
    with db() as c: return [task_json(c,t,u['id']) for t in visible_tasks(c,u['id'])]
@app.post('/api/tasks',status_code=201)
def create_task(data:TaskIn,u=Depends(current_user)):
    with db() as c:
        validate_task(c,data,u['id']);stamp=now()
        tid=c.execute('INSERT INTO tasks(title,description,status,priority,deadline,project_id,assignee_id,labels,checklist,creator_id,created_at,updated_at,completed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',task_values(data)+(u['id'],stamp,stamp,stamp if data.status=='Выполнена' else None)).lastrowid
        event(c,tid,u['id'],'Создал(а) задачу')
        if data.assignee_id and data.assignee_id!=u['id']: notify(c,data.assignee_id,f'Вам назначена задача «{data.title}»','assignment',tid,data.project_id)
        return task_json(c,task_access(c,tid,u['id']),u['id'])
@app.get('/api/tasks/{tid}')
def task_detail(tid:int,u=Depends(current_user)):
    with db() as c:
        result=task_json(c,task_access(c,tid,u['id']),u['id'])
        result['comments']=[dict(x) for x in c.execute('SELECT c.*,u.display_name,u.username FROM comments c JOIN users u ON u.id=c.author_id WHERE task_id=? ORDER BY c.id',(tid,))]
        result['events']=[dict(x) for x in c.execute('SELECT e.*,u.display_name FROM events e JOIN users u ON u.id=e.user_id WHERE task_id=? ORDER BY e.id DESC LIMIT 30',(tid,))]
        return result
@app.put('/api/tasks/{tid}')
def edit_task(tid:int,data:TaskIn,u=Depends(current_user)):
    with db() as c:
        old=task_access(c,tid,u['id'])
        if old['project_id']!=data.project_id: raise HTTPException(400,'Проект существующей задачи изменить нельзя')
        validate_task(c,data,u['id']);stamp=now()
        completed=(old['completed_at'] or stamp) if data.status=='Выполнена' else None
        c.execute('UPDATE tasks SET title=?,description=?,status=?,priority=?,deadline=?,project_id=?,assignee_id=?,labels=?,checklist=?,updated_at=?,completed_at=? WHERE id=?',task_values(data)+(stamp,completed,tid))
        event(c,tid,u['id'],'Обновил(а) задачу')
        for recipient in recipients(c,task_access(c,tid,u['id']))-{u['id']}:
            assigned=recipient==data.assignee_id and old['assignee_id']!=data.assignee_id
            notify(c,recipient,('Вам назначена задача: ' if assigned else 'Обновлена задача: ')+data.title,'assignment' if assigned else 'update',tid,data.project_id)
        return task_json(c,task_access(c,tid,u['id']),u['id'])
@app.patch('/api/tasks/{tid}/status')
def change_status(tid:int,data:StatusIn,u=Depends(current_user)):
    with db() as c:
        t=task_access(c,tid,u['id']);stamp=now()
        if t['status']==data.status: return task_json(c,t,u['id'])
        c.execute('UPDATE tasks SET status=?,updated_at=?,completed_at=? WHERE id=?',(data.status,stamp,stamp if data.status=='Выполнена' else None,tid))
        event(c,tid,u['id'],'Изменил(а) статус: '+data.status)
        for recipient in recipients(c,t)-{u['id']}: notify(c,recipient,f"«{t['title']}»: {data.status}",'update',tid,t['project_id'])
        return task_json(c,task_access(c,tid,u['id']),u['id'])
@app.delete('/api/tasks/{tid}')
def delete_task(tid:int,u=Depends(current_user)):
    with db() as c:
        task_access(c,tid,u['id']);c.execute('DELETE FROM tasks WHERE id=?',(tid,))
    return {'ok':True}
@app.post('/api/tasks/{tid}/comments',status_code=201)
def add_comment(tid:int,data:CommentIn,u=Depends(current_user)):
    with db() as c:
        t=task_access(c,tid,u['id'])
        c.execute('INSERT INTO comments(task_id,author_id,body,created_at) VALUES(?,?,?,?)',(tid,u['id'],data.body,now()))
        ids=recipients(c,t)
        if t['project_id']:
            mentioned=set(re.findall(r'@([a-zA-Z0-9_.-]+)',data.body))
            for member in c.execute('SELECT u.id,u.username FROM users u JOIN members m ON m.user_id=u.id WHERE m.project_id=?',(t['project_id'],)):
                if member['username'].lower() in {x.lower() for x in mentioned}: ids.add(member['id'])
        for uid in ids-{u['id']}: notify(c,uid,f"{u['display_name']}: новый комментарий к «{t['title']}»",'comment',tid,t['project_id'])
    return {'ok':True}
@app.post('/api/tasks/{tid}/subscribe')
def subscribe(tid:int,data:Decision,u=Depends(current_user)):
    with db() as c:
        task_access(c,tid,u['id'])
        if data.accept: c.execute('INSERT OR IGNORE INTO subscriptions VALUES(?,?)',(tid,u['id']))
        else: c.execute('DELETE FROM subscriptions WHERE task_id=? AND user_id=?',(tid,u['id']))
    return {'ok':True}
@app.post('/api/tasks/{tid}/timer')
def timer(tid:int,data:Decision,u=Depends(current_user)):
    with db() as c:
        task_access(c,tid,u['id']);stamp=int(time.time())
        if data.accept:
            try: c.execute('INSERT INTO time_entries(task_id,user_id,started_at) VALUES(?,?,?)',(tid,u['id'],stamp))
            except sqlite3.IntegrityError: raise HTTPException(409,'У вас уже запущен таймер. Сначала остановите его')
        else: c.execute('UPDATE time_entries SET stopped_at=? WHERE user_id=? AND task_id=? AND stopped_at IS NULL',(stamp,u['id'],tid))
    return {'ok':True}

@app.get('/api/notifications')
def notifications(u=Depends(current_user)):
    deadline_notifications()
    with db() as c:
        return [dict(x) for x in c.execute('SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 200',(u['id'],))]
@app.post('/api/notifications/read')
def read_notifications(u=Depends(current_user)):
    with db() as c: c.execute('UPDATE notifications SET read=1 WHERE user_id=?',(u['id'],))
    return {'ok':True}
@app.post('/api/notifications/{nid}/read')
def read_notification(nid:int,u=Depends(current_user)):
    with db() as c: c.execute('UPDATE notifications SET read=1 WHERE id=? AND user_id=?',(nid,u['id']))
    return {'ok':True}
@app.get('/api/analytics')
def analytics(u=Depends(current_user)):
    with db() as c:
        data=[dict(t) for t in visible_tasks(c,u['id'])]
        mine=[t for t in data if t['assignee_id']==u['id']]
        def metrics(items):
            return {'total':len(items),'done':sum(t['status']=='Выполнена' for t in items),'active':sum(t['status']!='Выполнена' for t in items),'overdue':sum(bool(t['deadline'] and t['deadline']<today().isoformat() and t['status']!='Выполнена') for t in items)}
        days=[(today()-timedelta(days=i)).isoformat() for i in range(6,-1,-1)]
        seconds=c.execute('SELECT COALESCE(SUM(COALESCE(stopped_at,?)-started_at),0) FROM time_entries WHERE user_id=?',(int(time.time()),u['id'])).fetchone()[0]
        return {'all':metrics(data),'mine':metrics(mine),'daily':[{'date':d,'count':sum(bool(t['completed_at'] and t['completed_at'][:10]==d) for t in data)} for d in days],'seconds':seconds}

@app.get('/api/calendar.ics')
def calendar_export(u=Depends(current_user)):
    def esc(s): return str(s).replace('\\','\\\\').replace('\n','\\n').replace(';','\\;').replace(',','\\,').replace('\r','')
    lines=['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//TaskFlow//RU','CALSCALE:GREGORIAN']
    with db() as c:
        for t in visible_tasks(c,u['id']):
            if not t['deadline']: continue
            start=date.fromisoformat(t['deadline']);end=start+timedelta(days=1)
            lines+=['BEGIN:VEVENT',f"UID:task-{t['id']}@taskflow",'DTSTAMP:'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'),'DTSTART;VALUE=DATE:'+start.strftime('%Y%m%d'),'DTEND;VALUE=DATE:'+end.strftime('%Y%m%d'),'SUMMARY:'+esc(t['title']),'DESCRIPTION:'+esc(t['description']),'END:VEVENT']
    lines+=['END:VCALENDAR']
    folded=[]
    for line in lines:
        buf=''
        for char in line:
            if len((buf+char).encode())>73: folded.append(buf);buf=' '
            buf+=char
        folded.append(buf)
    return Response('\r\n'.join(folded)+'\r\n',media_type='text/calendar',headers={'Content-Disposition':'attachment; filename="taskflow.ics"'})
