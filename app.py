import os,json,time,secrets,sqlite3,hmac
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from contextlib import contextmanager
DATABASE_URL=os.environ.get("DATABASE_URL", "").strip()
DB=os.environ.get('DB_PATH','exam.sqlite'); KEY=os.environ.get('ADMIN_KEY',''); DURATION=7200

def score(q,a):
 c=set(q['correct']); a=set(a); return max(0,len(c&a)-.25*len(c-a)-.5*len(a-c))
def validate(qs):
 if not isinstance(qs,list) or len(qs)!=40: raise ValueError('40 questions requises')
 for q in qs:
  if not isinstance(q['question'],str) or not q['question'].strip() or len(q['options'])!=5 or not all(isinstance(x,str) and x.strip() for x in q['options']) or not q['correct'] or len(set(q['correct']))!=len(q['correct']) or any(type(i)!=int or not 0<=i<5 for i in q['correct']) or len(q['explanations'])!=5 or not all(isinstance(x,str) and x.strip() for x in q['explanations']): raise ValueError('Question invalide : 5 propositions, indices corrects 0–4 et 5 explications nécessaires')
 return [{k:q[k] for k in ('question','options','correct','explanations')} for q in qs]
@contextmanager
def db():
 if DATABASE_URL:
  import psycopg
  with psycopg.connect(DATABASE_URL, sslmode='require', connect_timeout=10) as c:
   yield c
 else:
  c=sqlite3.connect(DB,timeout=10)
  try:
   with c:
    yield c
  finally:
   c.close()

def initialize():
 with db() as c:
  c.execute('CREATE TABLE IF NOT EXISTS rooms(code TEXT PRIMARY KEY, data TEXT NOT NULL)')
  if DATABASE_URL:
   c.execute('ALTER TABLE rooms ENABLE ROW LEVEL SECURITY')

def query(c,sql,args=()):
 return c.execute(sql.replace('?', '%s') if DATABASE_URL else sql,args)

class Handler(BaseHTTPRequestHandler):
 def sendj(self,x,status=200):
  b=json.dumps(x,ensure_ascii=False).encode(); self.send_response(status); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(b)
 def do_GET(self):
  path=urlsplit(self.path).path.rstrip('/') or '/'
  if path == '/favicon.ico': self.send_response(204); self.end_headers(); return
  if path not in ('/', '/index.html', '/admin'): self.sendj({'error':'Introuvable'},404); return
  b=Path(__file__).with_name('index.html').read_bytes(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(b)
 def do_POST(self):
  try:
   n=int(self.headers.get('Content-Length',0)); assert 0<n<2000000,'Requête trop grande'; p=json.loads(self.rfile.read(n)); self.sendj(self.action(p))
  except (AssertionError,ValueError,KeyError,TypeError) as e: self.sendj({'error':str(e) or 'Requête invalide'},400)
  except Exception: self.sendj({'error':'Erreur serveur ou base de données indisponible'},503)
 def action(self,p):
  action=p['action']; code=str(p.get('code','')).strip().upper(); assert 4<=len(code)<=32 and code.isalnum(),'Code : 4 à 32 lettres ou chiffres'; admin=bool(KEY) and hmac.compare_digest(str(p.get('key','')),KEY)
  with db() as c:
   if DATABASE_URL:
    c.execute('SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)',(code,))
   else:
    c.execute('BEGIN IMMEDIATE')
   row=query(c,'SELECT data FROM rooms WHERE code=?',(code,)).fetchone()
   if action=='create':
    assert admin,'Clé administrateur incorrecte'; assert not row,'Code déjà utilisé'; qs=validate(p['questions']); r={'questions':qs,'title':str(p.get('title','Examen blanc EVC'))[:150],'start':None,'mode':'independent' if p.get('mode')=='independent' else 'synchronized','players':[{'name':str(name)[:80],'token':str(secrets.randbelow(90000000)+10000000),'answers':{},'marks':[],'submitted':None,'joined':False} for name in p['names']]}
    if len(r['players'])==2:
     while r['players'][0]['token']==r['players'][1]['token']: r['players'][1]['token']=str(secrets.randbelow(90000000)+10000000)
    assert len(r['players']) in (1,2) and all(x['name'].strip() for x in r['players']) and len({x['name'] for x in r['players']})==len(r['players']),'Un ou deux noms distincts requis'; query(c,'INSERT INTO rooms VALUES(?,?)',(code,json.dumps(r))); return {'players':[{k:x[k] for k in ('name','token')} for x in r['players']]}
   assert row,'Salle inconnue'; r=json.loads(row[0]); now=time.time(); player=next((x for x in r['players'] if hmac.compare_digest(x['token'],str(p.get('token','')).strip().replace(' ','') if x['token'].isdigit() else str(p.get('token','')).strip())),None); assert admin or player is not None,'Accès refusé'
   mode=r.get('mode','synchronized')
   if action=='set_mode':
    assert admin and r['start'] is None,'Le mode ne peut être modifié qu’avant le premier départ'
    assert p.get('mode') in ('independent','synchronized'),'Mode inconnu'
    mode=r['mode']=p['mode']
   if action=='solo':
    assert admin and r['start'] is None,'Modification réservée à une salle non commencée'
    selected=[x for x in r['players'] if x['token']==str(p.get('keep_token',''))]
    assert len(selected)==1,'Candidat introuvable'
    r['players']=selected
   def started(x):
    return x.get('start') if mode=='independent' else r['start']
   # Les examens synchronisés déjà en cours gardent leur heure de départ.
   # En mode indépendant, chacun expire uniquement deux heures après son propre départ.
   for x in r['players']:
    t=started(x)
    if t is not None and x['submitted'] is None and now>=t+DURATION:
     x['submitted']=t+DURATION
   if player: player['joined']=True
   if action=='test_submit':
    assert player is not None and started(player) is None,'Test indisponible'
    assert type(p.get('answer')) is int and p['answer'] in (0,1,2),'Choisissez une réponse'
    player['test_done']=True; player['test_answer']=p['answer']
   if action=='start':
    if mode=='independent':
     assert player is not None and started(player) is None and player.get('test_done',False),'Validez votre test avant de commencer'
     player['start']=now
     if r['start'] is None: r['start']=now
    else:
     assert (admin or (player is not None and len(r['players'])==1)) and r['start'] is None and all(x.get('test_done',False) for x in r['players']),'Tous les candidats doivent valider le test'
     r['start']=now
   if action in ('save','submit'):
    assert player is not None and started(player) is not None,'Examen non commencé'
    # Un envoi tardif ne peut pas modifier la copie. Renvoyer l'état verrouillé
    # pour que le navigateur affiche la fin de l'épreuve, même après une coupure.
    if player['submitted'] is None:
     if action=='save':
      i=p['i']; a=p['answers']; assert type(i)==int and 0<=i<40 and isinstance(a,list) and all(type(j)==int and 0<=j<5 for j in a),'Réponse invalide'; player['answers'][str(i)]=sorted(set(a)); m=set(player['marks']); (m.add if p.get('mark') else m.discard)(i); player['marks']=sorted(m)
     else: player['submitted']=now
   query(c,'UPDATE rooms SET data=? WHERE code=?',(json.dumps(r),code))
   finished=all(x['submitted'] is not None for x in r['players'])
   start=started(player) if player is not None else r['start']
   out={'title':r['title'],'mode':mode,'room_start':r['start'],'start':start,'remaining':max(0,int(start+DURATION-now)) if start is not None else DURATION,'finished':finished,'players':[{k:x[k] for k in ('name','joined','submitted')} for x in r['players']]}
   out['players']=[dict(x,test_done=y.get('test_done',False),start=started(y)) for x,y in zip(out['players'],r['players'])]
   if admin: out['credentials']=[{k:x[k] for k in ('name','token')} for x in r['players']]
   if player is not None:
    out['me']=dict({k:player[k] for k in ('name','answers','marks','submitted')},test_done=player.get('test_done',False),test_answer=player.get('test_answer'))
    if start is not None: out['questions']=[{k:q[k] for k in ('question','options')} for q in r['questions']]
   can_see_results=finished or (mode=='independent' and (admin or (player is not None and player['submitted'] is not None)))
   if can_see_results:
    maximum=sum(len(q['correct']) for q in r['questions']); results=[]
    for x in r['players']:
     if x['submitted'] is None: continue
     pts=sum(score(q,x['answers'].get(str(i),[])) for i,q in enumerate(r['questions'])); results.append({'name':x['name'],'points':pts,'maximum':maximum,'note':20*pts/maximum})
    out['results']=sorted(results,key=lambda x:-x['points'])
    if player is not None and player['submitted'] is not None: out['correction']=r['questions']
   return out
if __name__=='__main__':
 if not KEY: raise SystemExit('Définir ADMIN_KEY avant de démarrer')
 if not DATABASE_URL: raise SystemExit('DATABASE_URL manquante : configurer Supabase dans Render')
 try:
  initialize()
 except Exception as e:
  print('Erreur PostgreSQL :',type(e).__name__,flush=True)
  print('Code SQL :',getattr(e,'sqlstate',None),flush=True)
  raise SystemExit('Echec de la connexion Supabase')
 print('Stockage PostgreSQL actif',flush=True)
 ThreadingHTTPServer(('0.0.0.0',int(os.environ.get('PORT','8000'))),Handler).serve_forever()
