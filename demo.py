"""Create isolated demonstration accounts through the running public API."""
from datetime import date, timedelta
import json
import os
import secrets
import urllib.error
import urllib.request

API=os.getenv('TASKFLOW_API','http://127.0.0.1:8001/api').rstrip('/')
def call(path,method='GET',body=None,token=None):
    headers={'Content-Type':'application/json'}
    if token: headers['Authorization']='Bearer '+token
    request=urllib.request.Request(API+path,data=json.dumps(body).encode() if body is not None else None,headers=headers,method=method)
    with urllib.request.urlopen(request,timeout=15) as r: return json.load(r)
def main():
    suffix=secrets.token_hex(3);password='Demo-'+secrets.token_urlsafe(9)
    users=[]
    for username,name in [('alex','Александр'),('denis','Денис')]:
        users.append(call('/register','POST',{'username':username+'_'+suffix,'display_name':name,'password':password}))
    a,b=users;token=a['access_token']
    p=call('/projects','POST',{'name':'Разработка TaskFlow','description':'От идеи до работающего приложения. Планируем, обсуждаем и создаём вместе.','color':'#7560d4'},token)['id']
    call(f'/projects/{p}/invitations','POST',{'username':b['user']['username']},token)
    invitation=call('/invitations',token=b['access_token'])[0]
    call(f"/invitations/{invitation['id']}/respond",'POST',{'accept':True},b['access_token'])
    records=[
        ('Собрать требования к проекту','Определить основные сценарии и возможности приложения.','Выполнена','Высокий',-3,['аналитика'],0),
        ('Подготовить макеты экранов','Продумать навигацию, карточки задач и адаптивную вёрстку.','В работе','Высокий',2,['дизайн','frontend'],1),
        ('Разработать API проектов','Добавить участников и проверку прав доступа.','В работе','Высокий',3,['backend'],0),
        ('Проверить мобильную версию','Проверить формы и доску на узком экране.','Новая','Средний',5,['тесты'],1),
        ('Обновить документацию','Описать запуск и основные пользовательские сценарии.','Новая','Низкий',-1,['документация'],0),
        ('Подготовить презентацию','Показать развитие проекта от v0.1 до полной версии.','Новая','Средний',7,['учёба'],0),
        ('Проверить авторизацию','Убедиться, что личные задачи недоступны другим пользователям.','Выполнена','Высокий',0,['тесты'],1),
    ]
    for title,description,status,priority,days,labels,assignee in records:
        task=call('/tasks','POST',{'title':title,'description':description,'status':status,'priority':priority,'deadline':(date.today()+timedelta(days=days)).isoformat(),'project_id':p,'assignee_id':users[assignee]['user']['id'],'labels':labels,'checklist':[{'text':'Подготовить результат','done':status=='Выполнена'},{'text':'Проверить и обсудить','done':status=='Выполнена'}]},token)
        if assignee==1:
            call(f"/tasks/{task['id']}/comments",'POST',{'body':'Первый вариант готов. @'+a['user']['username']+' посмотри, пожалуйста.'},b['access_token'])
    call('/tasks','POST',{'title':'Запланировать неделю','description':'Выбрать три главные цели и освободить время для важного.','deadline':date.today().isoformat(),'labels':['личное']},token)
    print('\nDemonstration data created. Sign in at http://localhost:3001')
    for item in users: print('Login: '+item['user']['username'])
    print('Password for both accounts: '+password)
    print('Keep these credentials to open the demo again.')
if __name__=='__main__':
    try: main()
    except urllib.error.URLError as e: raise SystemExit('Could not create demo data. Start backend first. '+str(e))
