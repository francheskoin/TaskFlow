import importlib.util
import os
from pathlib import Path
import tempfile
from datetime import date, timedelta
import pytest
from fastapi.testclient import TestClient

os.environ['TASKFLOW_DATA']=tempfile.mkdtemp(prefix='taskflow-tests-')
spec=importlib.util.spec_from_file_location('taskflow',Path(__file__).parents[1]/'backend'/'main.py')
mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)

@pytest.fixture
def c():
    with TestClient(mod.app) as client:
        with mod.db() as db:
            for table in ['notifications','events','subscriptions','comments','time_entries','tasks','invitations','members','projects','sessions','users']:
                db.execute('DELETE FROM '+table)
        yield client

def signup(c,name):
    r=c.post('/api/register',json={'username':name,'password':'Testpass123!','display_name':name})
    assert r.status_code==201,r.text
    d=r.json();return {'Authorization':'Bearer '+d['access_token']},d['user']['id']
def project(c,h):return c.post('/api/projects',headers=h,json={'name':'Учебный проект'}).json()['id']
def join(c,a,b,p):
    assert c.post(f'/api/projects/{p}/invitations',headers=a,json={'username':'bob'}).status_code==201
    invite=c.get('/api/invitations',headers=b).json()[0]
    assert c.post(f"/api/invitations/{invite['id']}/respond",headers=b,json={'accept':True}).status_code==200

def test_auth_validation_and_revocation(c):
    a,_=signup(c,'alice')
    assert c.get('/api/tasks').status_code==401
    assert c.post('/api/login',json={'username':'alice','password':'wrongpass'}).status_code==401
    assert c.post('/api/register',json={'username':'alice','password':'Testpass123!','display_name':'A'}).status_code==409
    assert c.post('/api/tasks',headers=a,json={'title':'   '}).status_code==422
    assert c.post('/api/tasks',headers=a,json={'title':'Test','deadline':'not-a-date'}).status_code==422
    assert c.post('/api/logout',headers=a).status_code==200
    assert c.get('/api/me',headers=a).status_code==401

def test_personal_tasks_are_private_and_persistent(c):
    a,aid=signup(c,'alice');b,_=signup(c,'bob')
    t=c.post('/api/tasks',headers=a,json={'title':'Личное','labels':['учёба'],'checklist':[{'text':'Первый шаг'}]}).json()
    assert t['assignee_id']==aid
    for method in ['get','delete']:
        assert getattr(c,method)(f"/api/tasks/{t['id']}",headers=b).status_code==404
    assert c.get('/api/tasks',headers=b).json()==[]
    assert c.get(f"/api/tasks/{t['id']}",headers=a).json()['checklist'][0]['text']=='Первый шаг'
    assert c.patch(f"/api/tasks/{t['id']}/status",headers=a,json={'status':'Выполнена'}).json()['completed_at']
    assert c.get('/api/analytics',headers=a).json()['mine']['done']==1

def test_team_flow_notifications_and_permissions(c):
    a,aid=signup(c,'alice');b,bid=signup(c,'bob');outsider,oid=signup(c,'outsider');p=project(c,a)
    assert c.get('/api/projects',headers=b).json()==[]
    join(c,a,b,p)
    assert len(c.get('/api/projects',headers=b).json())==1
    assert c.post(f'/api/projects/{p}/invitations',headers=b,json={'username':'outsider'}).status_code==403
    assert c.post('/api/tasks',headers=a,json={'title':'Bad','project_id':p,'assignee_id':oid}).status_code==400
    payload={'title':'Командная задача','project_id':p,'assignee_id':bid,'deadline':(date.today()-timedelta(days=2)).isoformat(),'priority':'Высокий'}
    t=c.post('/api/tasks',headers=a,json=payload).json();tid=t['id']
    assert c.get(f'/api/tasks/{tid}',headers=outsider).status_code==404
    assert c.post(f'/api/tasks/{tid}/comments',headers=b,json={'body':'@alice Готово к проверке'}).status_code==201
    detail=c.get(f'/api/tasks/{tid}',headers=a).json()
    assert detail['comments'][0]['username']=='bob'
    assert detail['comments'][0]['created_at']
    notes=c.get('/api/notifications',headers=b).json()
    assert {'assignment','overdue'}<={n['kind'] for n in notes}
    assert len(c.get('/api/notifications',headers=b).json())==len(notes)
    assert any(n['kind']=='comment' for n in c.get('/api/notifications',headers=a).json())
    assert c.put(f'/api/tasks/{tid}',headers=b,json={**payload,'title':'Исправлено','checklist':[{'text':'Проверка','done':True}]}).status_code==200
    assert c.delete(f'/api/projects/{p}',headers=b).status_code==403
    assert c.delete(f'/api/projects/{p}/members/{bid}',headers=a).status_code==200
    assert c.get(f'/api/tasks/{tid}',headers=b).status_code==404
    assert c.get('/api/notifications',headers=b).json()==[]
    assert c.get(f'/api/tasks/{tid}',headers=a).json()['assignee_id'] is None
    assert c.delete(f'/api/projects/{p}',headers=a).status_code==200
    assert c.get('/api/tasks',headers=a).json()==[]

def test_subscription_timer_export_and_dates(c):
    a,aid=signup(c,'alice');b,bid=signup(c,'bob');p=project(c,a);join(c,a,b,p)
    t=c.post('/api/tasks',headers=a,json={'title':'Задача, важная','description':'Строка\nЕщё строка','project_id':p,'deadline':date.today().isoformat()}).json();tid=t['id']
    assert c.post(f'/api/tasks/{tid}/subscribe',headers=b,json={'accept':True}).status_code==200
    c.patch(f'/api/tasks/{tid}/status',headers=a,json={'status':'В работе'})
    assert any(n['kind']=='update' for n in c.get('/api/notifications',headers=b).json())
    assert c.post(f'/api/tasks/{tid}/timer',headers=b,json={'accept':True}).status_code==200
    assert c.post(f'/api/tasks/{tid}/timer',headers=b,json={'accept':True}).status_code==409
    assert c.get(f'/api/tasks/{tid}',headers=b).json()['timer_started']
    assert c.post(f'/api/tasks/{tid}/timer',headers=b,json={'accept':False}).status_code==200
    ics=c.get('/api/calendar.ics',headers=b)
    assert 'BEGIN:VEVENT' in ics.text and 'Задача\\, важная' in ics.text
    assert c.post('/api/notifications/read',headers=b).status_code==200
    assert all(n['read'] for n in c.get('/api/notifications',headers=b).json())

def test_invitation_is_owned_and_cannot_be_accepted_twice(c):
    a,_=signup(c,'alice');b,_=signup(c,'bob');o,_=signup(c,'other');p=project(c,a)
    c.post(f'/api/projects/{p}/invitations',headers=a,json={'username':'bob'})
    invite=c.get('/api/invitations',headers=b).json()[0]['id']
    assert c.post(f'/api/invitations/{invite}/respond',headers=o,json={'accept':True}).status_code==404
    assert c.post(f'/api/invitations/{invite}/respond',headers=b,json={'accept':True}).status_code==200
    assert c.post(f'/api/invitations/{invite}/respond',headers=b,json={'accept':True}).status_code==404

def test_task_project_cannot_change(c):
    a,_=signup(c,'alice');p=project(c,a)
    t=c.post('/api/tasks',headers=a,json={'title':'Личная'}).json()
    assert c.put(f"/api/tasks/{t['id']}",headers=a,json={'title':'Личная','project_id':p}).status_code==400

def test_removed_creator_does_not_receive_deadline_notifications(c):
    a,_=signup(c,'alice');b,bid=signup(c,'bob');p=project(c,a);join(c,a,b,p)
    c.post('/api/tasks',headers=b,json={'title':'Создана участником','project_id':p,'deadline':(date.today()-timedelta(days=1)).isoformat()})
    c.delete(f'/api/projects/{p}/members/{bid}',headers=a)
    assert c.get('/api/notifications',headers=b).json()==[]
    assert any(n['kind']=='overdue' for n in c.get('/api/notifications',headers=a).json())
