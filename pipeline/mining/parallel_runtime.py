"""Bounded, read-only GitHub transport. No import I/O or credentials."""
import collections,concurrent.futures,datetime,http.client,json,ssl,threading,time,urllib.parse

class PersistentTransport:
 def __init__(self):self.local=threading.local();self.connections=[];self.lock=threading.Lock()
 def send(self,path,body,headers):
  if not path.startswith('/') or path.startswith('//'):raise ValueError('Invalid relative API path')
  connection=getattr(self.local,'connection',None)
  if connection is None:
   connection=http.client.HTTPSConnection('api.github.com',timeout=45,context=ssl.create_default_context());self.local.connection=connection
   with self.lock:self.connections.append(connection)
  try:
   connection.request('POST' if body is not None else 'GET',path,body=json.dumps(body).encode() if body is not None else None,headers=headers)
   response=connection.getresponse();raw=response.read();status=response.status;result_headers={k.lower():v for k,v in response.getheaders()};close=response.will_close;response.close()
   if close:connection.close();self.local.connection=None
   try:parsed=json.loads(raw) if raw else None
   except json.JSONDecodeError:
    if status==200:raise
    parsed=None
   if status==200 and not isinstance(parsed,(dict,list)):raise json.JSONDecodeError('Malformed successful API response','',0)
   return status,result_headers,parsed
  except Exception:
   connection.close();self.local.connection=None;raise
 def close(self):
  # Called after executor settlement, never while worker requests are active.
  with self.lock:
   for connection in self.connections:connection.close()

class ConcurrentGitHub:
 """All quota/rotation/rate reservation state guarded by one Condition.
 Headers can arrive out of order; remaining is a conservative minimum after
 accounting for reservations. One point reserved per read/query; >1 cost
 reservations are corrected downwards from the returned authoritative budget.
 """
 def __init__(self,root,tokens,Retryable,Blocked,atomic,initial_quotas=None,initial_state=None,transport=None,clock=time.time):
  self.root=root;self.tokens=tokens;self.Retryable=Retryable;self.Blocked=Blocked;self.atomic=atomic;self.transport=transport or PersistentTransport();self.clock=clock
  state=initial_state or {};self.cv=threading.Condition();self.index=0;self.disabled={i-1 for i in state.get('disabled_credential_indices',[])};self.global_wait=state.get('global_resume_at',0);self.next={};self.budgets={};self.inflight=collections.Counter();self.rate_next={};self.calls=0;self.attempts=0;self.peak=0;self.active=0;self.latencies=collections.Counter();self.retries=0;self.closed=False;self.pacing_multiplier=1.0;self.per_account_inflight=3
  for key,value in (initial_quotas or {}).items():
   token,resource=key.split(':');self.budgets[(int(token)-1,resource)]={'remaining':value['remaining'],'reset':value['reset']}
 def event_locked(self,obj):
  with (self.root/'api_events.jsonl').open('a') as f:f.write(json.dumps({'at':datetime.datetime.now(datetime.timezone.utc).isoformat(),**obj})+'\n')
 def reserve(self,resource):
  with self.cv:
   while True:
    if self.closed:raise self.Retryable('Transport is settled')
    now=self.clock();active=[i for i in range(len(self.tokens)) if i not in self.disabled]
    if not active:raise self.Blocked('All existing authorized credentials failed authentication')
    wait=max(self.global_wait-now,self.rate_next.get(resource,0)-now,0)
    eligible=[]
    for i in active:
     key=(i,resource);budget=self.budgets.get(key)
     if budget and now>=budget['reset']:self.budgets.pop(key);budget=None
     if self.inflight[key]>=self.per_account_inflight or self.next.get(key,0)>now:continue
     if budget and budget['remaining']<=5:continue
     eligible.append(i)
    if wait<=0 and eligible:
     chosen=next(i for i in [(self.index+k)%len(self.tokens) for k in range(len(self.tokens))] if i in eligible);self.index=(chosen+1)%len(self.tokens);key=(chosen,resource)
     if key in self.budgets:self.budgets[key]['remaining']-=1
     self.inflight[key]+=1;self.active+=1;self.peak=max(self.peak,self.active);self.attempts+=1
     # Global smooth pacing stays below documented secondary point ceilings.
     self.rate_next[resource]=now+self.pacing_multiplier*({'core':1/14.5,'graphql':1/30,'search':1/1.5}[resource])
     if resource=='search':self.next[key]=now+2.2
     return chosen
    future=[self.next.get((i,resource),0) for i in active]+[b['reset'] for (i,r),b in self.budgets.items() if i in active and r==resource and b['remaining']<=5]
    if wait<=0:wait=min([t-now for t in future if t>now] or [.05])
    self.cv.wait(timeout=min(30,max(.01,wait)))
 def record_budget_locked(self,i,resource,remaining,reset):
  key=(i,resource);old=self.budgets.get(key)
  if old and reset<old['reset']:return
  if old and old['reset']==reset:old['remaining']=min(old['remaining'],remaining)
  else:self.budgets[key]={'remaining':remaining,'reset':reset}
 def checkpoint_locked(self):
  resources={str(i+1)+':'+r:dict(b) for (i,r),b in self.budgets.items()}
  self.atomic(self.root/'quota_checkpoint.json',{'request_count_this_process':self.calls,'request_attempts_this_process':self.attempts,'resources':resources,'disabled_credential_indices':[i+1 for i in sorted(self.disabled)],'peak_inflight_requests':self.peak,'response_seconds_by_resource':dict(self.latencies),'retry_count':self.retries,'global_resume_at':self.global_wait})
 def request(self,path,body=None,resource='core'):
  if resource not in ('core','graphql','search'):raise ValueError('Unknown quota resource')
  if not path.startswith('/') or path.startswith('//'):raise ValueError('Only relative api.github.com paths allowed')
  for attempt in range(12):
   i=self.reserve(resource);started=self.clock();retry=False;error=None;data=None;headers={};status=0
   try:
    status,headers,data=self.transport.send(path,body,{'Authorization':'Bearer '+self.tokens[i],'Accept':'application/vnd.github+json','User-Agent':'OSS-research-corpus-collector','X-GitHub-Api-Version':'2022-11-28','Content-Type':'application/json'})
   except (OSError,TimeoutError,http.client.HTTPException,json.JSONDecodeError):error='Transient transport failure';retry=True
   with self.cv:
    elapsed=max(0,self.clock()-started);self.latencies[resource]+=elapsed;self.inflight[(i,resource)]-=1;self.active-=1;now=self.clock()
    if status:
     self.calls+=1
     if 'x-ratelimit-remaining' in headers:self.record_budget_locked(i,resource,int(headers['x-ratelimit-remaining']),float(headers.get('x-ratelimit-reset',now+3600)))
     rate=((data or {}).get('data') or {}).get('rateLimit') if isinstance(data,dict) else None
     if rate:self.record_budget_locked(i,'graphql',rate['remaining'],datetime.datetime.fromisoformat(rate['resetAt'].replace('Z','+00:00')).timestamp())
     if status==401:self.disabled.add(i);retry=True;self.event_locked({'credential_index':i+1,'status':401,'action':'disabled'})
     elif status in (403,429):
      retry=True
      if 'retry-after' in headers:
       self.pacing_multiplier=min(16,self.pacing_multiplier*2);self.global_wait=max(self.global_wait,now+max(60,float(headers['retry-after'])))
      elif headers.get('x-ratelimit-remaining')=='0':self.next[(i,resource)]=max(self.next.get((i,resource),0),float(headers.get('x-ratelimit-reset',now+60))+2)
      else:
       self.pacing_multiplier=min(16,self.pacing_multiplier*2);self.global_wait=max(self.global_wait,now+min(900,60*2**min(attempt,4)))
      self.event_locked({'status':status,'resource':resource,'action':'rate_wait','global_resume_at':self.global_wait})
     elif status>=500:retry=True;error='Transient GitHub server failure'
     elif 300<=status<400:error='GitHub redirect refused';retry=False
     elif status!=200:error='GitHub HTTP '+str(status);retry=False
     elif not isinstance(data,(dict,list)):error='Malformed successful API response';retry=True
     elif resource=='graphql' and isinstance(data,dict) and data.get('errors'):
      errors=data['errors'];messages=' '.join(e.get('message','').lower() for e in errors)
      if 'secondary' in messages or 'abuse' in messages:self.global_wait=max(self.global_wait,now+60*2**min(attempt,4));retry=True
      elif any(e.get('type')=='RATE_LIMITED' for e in errors) or 'rate limit' in messages:
       self.next[(i,resource)]=max(now+60,self.budgets.get((i,resource),{}).get('reset',now+60)+2);retry=True
      else:error='GraphQL returned errors; validation pending';retry=False
    if retry:
     self.retries+=1
     if error:self.next[(i,resource)]=max(self.next.get((i,resource),0),now+min(30,2+attempt))
    self.checkpoint_locked();self.cv.notify_all()
   if retry:continue
   if error:raise self.Retryable(error)
   return data,headers
  raise self.Retryable('Bounded request retries exhausted; validation pending')
 def stop(self):
  with self.cv:self.closed=True;self.cv.notify_all()
 def close(self):
  self.stop();self.transport.close()

def ordered_parallel(items,worker,commit,workers=24,lookahead=32,settle=None,stop=None):
 """Bounded submission; coordinator commits original order, never finish order.
 commit returns False at the exact target. Already queued futures cancel;
 running futures settle inside shutdown before transport is closed.
 """
 iterator=iter(items);pending=collections.deque();executor=concurrent.futures.ThreadPoolExecutor(max_workers=workers);submitted=0;committed=0;discarded=0
 def fill():
  nonlocal submitted
  while len(pending)<lookahead:
   try:item=next(iterator)
   except StopIteration:return
   pending.append((item,executor.submit(worker,item)));submitted+=1
 try:
  fill()
  while pending:
   item,future=pending.popleft()
   try:result=future.result()
   except BaseException:
    pending.appendleft((item,future));raise
   committed+=1
   if not commit(item,result):
    if stop:stop()
    for _,extra in pending:extra.cancel()
    discarded=len(pending);break
   fill()
 except BaseException:
  if stop:stop()
  raise
 finally:
  executor.shutdown(wait=True,cancel_futures=True)
  if settle:
   for item,future in pending:
    if future.cancelled():settle(item,None,'cancelled_before_start')
    else:
     try:result=future.result()
     except BaseException as error:settle(item,None,type(error).__name__)
     else:settle(item,result,None)
 return {'submitted':submitted,'committed':committed,'bounded_uncommitted_work':discarded,'workers':workers,'lookahead':lookahead}
