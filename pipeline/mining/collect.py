#!/usr/bin/env python3
"""Resumable collector. Import/compile perform no I/O, authentication or collection.
Run only after explicit parent review release: python3 collect.py --run-reviewed
"""
import argparse,collections,csv,datetime,hashlib,json,math,pathlib,random,re,time
import urllib.error,urllib.parse,urllib.request
from zoneinfo import ZoneInfo
ROOT=pathlib.Path(__file__).resolve().parent
VERSION='3.0-parallel-review'
SERIAL_SCHEMA_SHA='f27a7296d61a373db1e607af1911c01ba7d07f61e228790b72eb1235489c2981'
UTC=datetime.timezone.utc
LANGS={'JS+TS':['JavaScript','TypeScript'],'Python':['Python'],'Java+Kotlin':['Java','Kotlin'],'Go':['Go'],'Rust':['Rust'],'C++':['C++']}
STARS=['500..999','1000..4999','5000..14999','15000..49999','>=50000']

class Retryable(RuntimeError):pass
class Blocked(RuntimeError):pass

def years_before(dt,n):
 try:return dt.replace(year=dt.year-n)
 except ValueError:return dt.replace(year=dt.year-n,day=28)
def parse_date(text):return datetime.datetime.fromisoformat(text.replace('Z','+00:00'))
def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def atomic(path,obj):
 path.parent.mkdir(exist_ok=True,parents=True);tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(json.dumps(obj,indent=2));tmp.replace(path)
def read(path,default=None):return json.loads(path.read_text()) if path.exists() else default

def credential_provider():
 import os
 tokens=[t.strip() for t in os.environ.get('GITHUB_TOKENS',os.environ.get('GITHUB_TOKEN','')).split(',') if t.strip()]
 if not tokens:raise Blocked('Set GITHUB_TOKEN or comma-separated GITHUB_TOKENS.')
 return tokens

class NoRedirect(urllib.request.HTTPRedirectHandler):
 def redirect_request(self,req,fp,code,msg,headers,newurl):
  # Never forward Authorization to a redirect, including another GitHub host.
  raise urllib.error.HTTPError(req.full_url,code,'Redirect refused',headers,fp)

class GitHub:
 def __init__(self,root,tokens):
  self.root=root;self.tokens=tokens;self.index=0;self.disabled=set();self.next={};self.global_wait=0;self.quotas={};self.calls=0;self.last_used=None
  self.opener=urllib.request.build_opener(NoRedirect())
 def event(self,obj):
  with (self.root/'api_events.jsonl').open('a') as f:f.write(json.dumps({'at':datetime.datetime.now(UTC).isoformat(),**obj})+'\n')
 def request(self,path,body=None,resource='core'):
  if not path.startswith('/') or path.startswith('//'):raise ValueError('API path must be relative')
  for attempt in range(20):
   active=[i for i in range(len(self.tokens)) if i not in self.disabled]
   if not active:raise Blocked('All existing credentials failed authentication')
   now=time.time()
   if now<self.global_wait:time.sleep(min(30,self.global_wait-now));continue
   eligible=[i for i in active if self.next.get((i,resource),0)<=now]
   if not eligible:
    time.sleep(min(30,max(1,min(self.next.get((i,resource),0) for i in active)-now)));continue
   i=next(j for j in [(self.index+k)%len(self.tokens) for k in range(len(self.tokens))] if j in eligible);self.index=(i+1)%len(self.tokens)
   req=urllib.request.Request('https://api.github.com'+path,data=json.dumps(body).encode() if body is not None else None,headers={'Authorization':'Bearer '+self.tokens[i],'Accept':'application/vnd.github+json','User-Agent':'OSS-research-corpus-collector','X-GitHub-Api-Version':'2022-11-28','Content-Type':'application/json'})
   try:
    with self.opener.open(req,timeout=60) as response:headers={k.lower():v for k,v in response.headers.items()};data=json.load(response);status=response.status
   except urllib.error.HTTPError as e:
    headers={k.lower():v for k,v in e.headers.items()};status=e.code
    if status==401:
     self.disabled.add(i);self.event({'credential_index':i+1,'status':401,'action':'disabled'});continue
    if status in (403,429):
     remaining=headers.get('x-ratelimit-remaining');reset=float(headers.get('x-ratelimit-reset','0'))
     if remaining=='0':self.next[(i,resource)]=max(time.time()+2,reset+2)
     else:self.global_wait=time.time()+max(60,float(headers.get('retry-after','60')))*(1+attempt//4)
     self.event({'status':status,'resource':resource,'credential_index':i+1,'action':'primary_resource_wait' if remaining=='0' else 'global_secondary_wait'});continue
    if status in (500,502,503,504):time.sleep(min(30,2+attempt));continue
    if 300<=status<400:raise Blocked('GitHub redirect refused; validate canonical names before retry')
    raise Retryable('GitHub HTTP '+str(status)) from None
   except (TimeoutError,OSError,json.JSONDecodeError):time.sleep(min(30,2+attempt));continue
   self.calls+=1
   # GraphQL has an independent resource budget; returned rateLimit overrides HTTP headers.
   remaining=int(headers.get('x-ratelimit-remaining','100'));reset=float(headers.get('x-ratelimit-reset','0'))
   if resource=='graphql':
    rate=(data.get('data') or {}).get('rateLimit') or {}
    if rate:remaining=rate['remaining'];reset=parse_date(rate['resetAt']).timestamp()
    errors=data.get('errors') or []
    if errors:
     if any(e.get('type')=='RATE_LIMITED' or 'rate limit' in e.get('message','').lower() for e in errors):
      self.next[(i,resource)]=max(reset+2,time.time()+60);continue
     raise Retryable('GraphQL returned errors; no eligibility exclusion recorded')
   self.quotas[str(i+1)+':'+resource]={'remaining':remaining,'reset':reset}
   if remaining<2:self.next[(i,resource)]=max(reset+2,time.time()+60)
   if resource=='search':self.next[(i,resource)]=max(self.next.get((i,resource),0),time.time()+2.2)
   atomic(self.root/'quota_checkpoint.json',{'request_count_this_process':self.calls,'resources':self.quotas,'disabled_credential_indices':[i+1 for i in self.disabled]});time.sleep(.12)
   self.last_used=i
   return data,headers
  raise Retryable('API retry window exhausted; checkpoint preserved')
 def authenticate(self):
  # Cyclic GET /user checks all four; account IDs used only in memory.
  ids=[];checked=set()
  for i in range(4):
   if i in self.disabled or i in checked:continue
   self.index=i;data,_=self.request('/user')
   checked.add(self.last_used);identity=data.get('id')
   if not isinstance(identity,int):raise Blocked('Credential account identity unavailable')
   if identity in ids:raise Blocked('Authorized tokens share an account; independent quotas unavailable')
   ids.append(identity)
  active=set(range(4))-self.disabled
  if not active or checked!=active or len(ids)!=len(active):raise Blocked('Available authorized credentials not all verified as distinct accounts')
  self.event({'authenticated_distinct_account_count':len(ids),'account_identifiers':'not_persisted','disabled_credential_indices':[i+1 for i in self.disabled]})

class Collector:
 def __init__(self,root,config,api):
  self.root=root;self.config=config;self.api=api;self.cutoff=parse_date(config['cutoff_utc']);self.recent=years_before(self.cutoff,1);self.seed=config['seed']
  self.script_hash=hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest();self.license_source=read(root/'license_source.json');license_bytes=(root/'spdx_licenses.json').read_bytes()
  if hashlib.sha256(license_bytes).hexdigest()!=self.license_source['sha256']:raise Blocked('SPDX metadata checksum mismatch')
  self.osi_ids={r['licenseId'] for r in json.loads(license_bytes)['licenses'] if r.get('isOsiApproved')}
  previous=read(root/'run_manifest.json') or {}
  if previous.get('config_digest')!=digest(config):raise Blocked('Cannot migrate different configuration')
  serial_bytes=(root/'collect_reviewed_serial.py').read_bytes()
  if hashlib.sha256(serial_bytes).hexdigest()!=SERIAL_SCHEMA_SHA:raise Blocked('Reviewed serial schema source checksum mismatch')
  expected=digest({'version':'2.0-review','config':config,'script_hash':SERIAL_SCHEMA_SHA,'license_source':self.license_source})
  if previous.get('provenance')!=expected:raise Blocked('Previous checkpoint/schema provenance mismatch')
  self.provenance=expected;self.cache=root/'cache';self.cache.mkdir(exist_ok=True)
  atomic(root/'run_manifest.json',{'collector_version':VERSION,'config_digest':digest(config),'provenance':self.provenance,'script_sha256':SERIAL_SCHEMA_SHA,'executor_sha256':self.script_hash,'transport_sha256':hashlib.sha256((root/'parallel_runtime.py').read_bytes()).hexdigest(),'migration':'transport/scheduling only; retained reviewed eligibility schema and acquisition provenance','cutoff_utc':self.cutoff.isoformat(),'cutoff_toronto':self.cutoff.astimezone(ZoneInfo('America/Toronto')).isoformat()})
 def cached(self,key,fn):
  path=self.cache/(digest([self.provenance,key])+'.json');entry=read(path)
  if entry:
   if entry.get('provenance')!=self.provenance:raise Blocked('Cache provenance mismatch')
   return entry['data']
  result=fn();atomic(path,{'provenance':self.provenance,'key':key,'data':result});return result
 def search(self,q,page=1):
  def fetch():
   result,_=self.api.request('/search/repositories?'+urllib.parse.urlencode({'q':q,'per_page':100,'page':page,'sort':'stars','order':'desc'}),resource='search')
   if result.get('incomplete_results') or 'items' not in result:raise Retryable('Incomplete search response; retry uncached')
   return result
  d=self.cached(['search',q,page],fetch)
  if d.get('incomplete_results') or not isinstance(d.get('items'),list):raise Blocked('Invalid cached search response')
  return d
 def leaves(self,base,lo,hi,lowstar,highstar):
  q=base+' stars:'+str(lowstar)+'..'+str(highstar)+' created:'+lo.isoformat()+'..'+hi.isoformat();d=self.search(q);n=d['total_count']
  if n>1000:
   if lo<hi:
    mid=lo+(hi-lo)//2;return self.leaves(base,lo,mid,lowstar,highstar)+self.leaves(base,mid+datetime.timedelta(days=1),hi,lowstar,highstar)
   if lowstar<highstar:
    mid=(lowstar+highstar)//2;return self.leaves(base,lo,hi,lowstar,mid)+self.leaves(base,lo,hi,mid+1,highstar)
   raise Blocked('Atomic query exceeds 1000; frame cannot be enumerated honestly')
  return [{'query':q,'count':n}]
 def acquire(self,limit):
  day=self.cutoff.date();bands=[(years_before(day,3),years_before(day,1)),(years_before(day,5),years_before(day,3)),(datetime.date(2007,1,1),years_before(day,5))]
  pool={};reports=[]
  for group,languages in LANGS.items():
   for star in STARS:
    lower,upper=map(int,star.split('..')) if '..' in star else (50000,1000000000)
    for age,(lo,exclusivehi) in enumerate(bands):
     cell=[group,star,age];leaves=[]
     for language in languages:
      base='is:public fork:false archived:false language:'+language+' pushed:>='+self.recent.date().isoformat()
      leaves+=self.leaves(base,lo,exclusivehi-datetime.timedelta(days=1),lower,upper)
     total=sum(x['count'] for x in leaves);rng=random.Random(str(self.seed)+json.dumps(cell));positions=list(range(total));rng.shuffle(positions);positions=positions[:min(limit,total)];chosen=[];missing=0;offset=0
     for leaf in leaves:
      for pos in [p-offset for p in positions if offset<=p<offset+leaf['count']]:
       response=self.search(leaf['query'],pos//100+1);items=response['items']
       if pos%100>=len(items):missing+=1;continue
       row=items[pos%100];row['_proxy_cell']=cell;row['_candidate_probability']=min(limit,total)/total;pool[str(row['id'])]=row;chosen.append(row['id'])
      offset+=leaf['count']
     reports.append({'cell':cell,'observed_search_count':total,'attempted_rank_positions':min(limit,total),'retrieved_positions':len(chosen),'missing_positions':missing,'leaves':leaves});atomic(self.root/'frame_progress.json',{'provenance':self.provenance,'per_cell_limit':limit,'cells':reports});atomic(self.root/'pool_progress.json',{'provenance':self.provenance,'items':list(pool.values())});print('frame',group,star,age,total,len(pool),flush=True)
  atomic(self.root/'search_frame.json',{'provenance':self.provenance,'per_cell_limit':limit,'cells':reports});atomic(self.root/'candidate_pool.json',{'provenance':self.provenance,'items':list(pool.values())});return list(pool.values()),sum(r['observed_search_count'] for r in reports)
 def graphql(self,query):
  d,_=self.api.request('/graphql',{'query':'query { rateLimit { remaining resetAt cost } '+query+' }'},'graphql');return d.get('data') or {}
 def validate(self,r):
  name=r['full_name'];owner,repo=name.split('/');literal='repository(owner:'+json.dumps(owner)+',name:'+json.dumps(repo)+')'
  data=self.graphql(literal+' { id databaseId nameWithOwner isPrivate isFork isArchived stargazerCount pushedAt updatedAt primaryLanguage { name } licenseInfo { spdxId name pseudoLicense url } pullRequests(states:[CLOSED,MERGED]) { totalCount } defaultBranchRef { name target { ... on Commit { history { totalCount } committedDate oid } } } }');v=data.get('repository')
  if not v:raise Retryable('Repository metadata unavailable; possible rename/deletion')
  out={'provenance':self.provenance,'repository':v['nameWithOwner'],'github_id':r['id'],'candidate_probability':r['_candidate_probability'],'proxy_cell':r['_proxy_cell'],'checked_at':datetime.datetime.now(UTC).isoformat(),'status':'excluded','reasons':[],'metadata':v,'executor_sha256':self.script_hash}
  if v['databaseId']!=r['id']:raise Retryable('Immutable repository ID mismatch; name changed or reused')
  branch=v.get('defaultBranchRef') or {};target=branch.get('target') or {};commits=target.get('history',{}).get('totalCount',0);license=v.get('licenseInfo') or {};out['license_osi_confirmed']=license.get('spdxId') in self.osi_ids and not license.get('pseudoLicense',True);out['license_evidence_source_sha256']=self.license_source['sha256'];language=(v.get('primaryLanguage') or {}).get('name')
  out['closed_including_merged_pr_count']=v['pullRequests']['totalCount'];out['language_group']=next((g for g,ls in LANGS.items() if language in ls),None)
  tests={'private':v['isPrivate'],'fork':v['isFork'],'archived':v['isArchived'],'stars_below_500':v['stargazerCount']<500,'commits_below_500_current':commits<500,'closed_prs_below_50':out['closed_including_merged_pr_count']<50,'license_not_confirmed_osi':not out['license_osi_confirmed'],'language_changed':not out['language_group'],'not_recently_pushed':not v.get('pushedAt') or parse_date(v['pushedAt'])<self.recent}
  out['reasons']=[k for k,val in tests.items() if val]
  if out['reasons']:return out
  canonical=v['nameWithOwner'];current_sha=target.get('oid')
  if not current_sha:raise Retryable('Missing default branch tip')
  # Find actual default-branch commit at/before fixed cutoff, anchored to fetched tip.
  commits_at_cutoff,_=self.api.request('/repos/'+canonical+'/commits?'+urllib.parse.urlencode({'sha':current_sha,'until':self.cutoff.isoformat(),'per_page':1}))
  if not isinstance(commits_at_cutoff,list) or not commits_at_cutoff:out['reasons']=['no_default_branch_commit_before_cutoff'];return out
  snapshot=commits_at_cutoff[0];sha=snapshot['sha'];latest=parse_date(snapshot['commit']['committer']['date']);out['latest_default_branch_commit_at']=latest.isoformat();out['default_branch_tip']=sha
  if latest>self.cutoff:raise Retryable('Commit API until bound violated')
  if latest<self.recent:out['reasons']=['no_default_branch_commit_in_preceding_calendar_year'];return out
  history=self.graphql(literal+' { databaseId object(expression:'+json.dumps(sha)+') { ... on Commit { history { totalCount } } } }').get('repository') or {}
  if history.get('databaseId')!=r['id']:raise Retryable('Repository ID changed during validation')
  out['commit_count']=((history.get('object') or {}).get('history') or {}).get('totalCount')
  if out['commit_count'] is None:raise Retryable('Snapshot commit count unavailable')
  if out['commit_count']<500:out['reasons']=['commits_below_500_at_snapshot'];return out
  contributors,_=self.api.request('/repos/'+canonical+'/contributors?per_page=100&anon=true')
  if not isinstance(contributors,list):raise Retryable('Contributor evidence unavailable')
  unique={c['id'] for c in contributors if c.get('type')=='User' and isinstance(c.get('id'),int) and not c.get('login','').endswith('[bot]')};out['eligible_contributor_lower_bound']=len(unique);out['contributors_first_page']=contributors
  if len(unique)<10:out['reasons']=['identified_nonbot_contributors_below_10_in_first100'];return out
  first,headers=self.api.request('/repos/'+canonical+'/commits?'+urllib.parse.urlencode({'sha':sha,'per_page':1}));link=headers.get('link','');last=re.search(r'<https://api.github.com([^>]+)>; rel="last"',link)
  oldest,_=self.api.request(last.group(1)) if last else (first,{})
  if not isinstance(oldest,list) or not oldest:raise Retryable('Oldest paginated commit unavailable')
  evidence=oldest[0];start=parse_date(evidence['commit']['committer']['date']);out['oldest_commit_evidence']=evidence;out['history_start']=start.isoformat();out['history_days']=(self.cutoff-start).total_seconds()/86400;out['actual_development_span_days']=(latest-start).total_seconds()/86400
  # Strict >one CALENDAR year between two actual commits, independent of creation date.
  if start>=years_before(latest,1):out['reasons']=['actual_development_span_not_strictly_over_calendar_year'];return out
  out['age_band']='[1,3)' if start>years_before(self.cutoff,3) else '[3,5)' if start>years_before(self.cutoff,5) else '>=5';stars=v['stargazerCount'];out['star_band']=next(b for b in STARS if ('..' in b and int(b.split('..')[0])<=stars<=int(b.split('..')[1])) or (b=='>=50000' and stars>=50000));out['history_scope']='reachable commits at observed default-branch SHA at/before cutoff; oldest pagination endpoint committer timestamp';out['status']='eligible';return out
 def load_validations(self):
  path=self.root/'validation.jsonl';records={}
  if not path.exists():return records
  raw=path.read_bytes();lines=raw.splitlines(keepends=True);valid_end=0
  for index,line in enumerate(lines):
   try:d=json.loads(line)
   except json.JSONDecodeError:
    if index!=len(lines)-1:raise Blocked('Corrupt middle validation record')
    atomic(self.root/'recovered_torn_tail.json',{'bytes_discarded':len(raw)-valid_end});path.write_bytes(raw[:valid_end]);break
   if d.get('provenance')!=self.provenance:raise Blocked('Validation provenance mismatch')
   records[d['github_id']]=d;valid_end+=len(line)
  if path.stat().st_size and not path.read_bytes().endswith(b'\n'):
   with path.open('ab') as f:f.write(b'\n')
  return records
 def append_validation(self,row):
  with (self.root/'validation.jsonl').open('a') as f:f.write(json.dumps(row)+'\n');f.flush()
 def select(self):
  from parallel_runtime import ordered_parallel
  records=self.load_validations();saved=read(self.root/'candidate_pool.json');frame=read(self.root/'search_frame.json')
  if not saved or saved.get('provenance')!=self.provenance or not frame or frame.get('provenance')!=self.provenance:raise Blocked('Reviewed complete candidate frame unavailable')
  pool=saved['items'];total=sum(c['observed_search_count'] for c in frame['cells']);limit=frame['per_cell_limit'];seen_limit=0
  while True:
   rng=random.Random(self.seed)
   for r in sorted(pool,key=lambda r:r['id']):r['_priority']=-math.log(max(rng.random(),1e-15))*r['_candidate_probability']
   pool.sort(key=lambda r:r['_priority']);by_cell=collections.defaultdict(list)
   for r in pool:by_cell[tuple(r['_proxy_cell'])].append(r)
   prefix=[by_cell[cell][j] for j in range(12) for cell in sorted(by_cell) if j<len(by_cell[cell])];prefixids={r['id'] for r in prefix};ordered=prefix+[r for r in pool if r['id'] not in prefixids]
   good=[d for d in records.values() if d['status']=='eligible']
   if len(good)>=1000:self.export(good[:1000],records,pool,total);return
   todo=[r for r in ordered if not records.get(r['id']) or records[r['id']]['status']=='validation_pending_retry']
   def worker(r):
    try:return self.validate(r)
    except Retryable as error:return {'provenance':self.provenance,'github_id':r['id'],'repository':r['full_name'],'status':'validation_pending_retry','reasons':[],'error':str(error),'checked_at':datetime.datetime.now(UTC).isoformat(),'executor_sha256':self.script_hash}
   def commit(r,result):
    self.append_validation(result);records[r['id']]=result
    if result['status']=='eligible':good.append(result)
    atomic(self.root/'checkpoint.json',{'provenance':self.provenance,'validated_distinct':len(records),'eligible':len(good),'pending_retry':sum(d['status']=='validation_pending_retry' for d in records.values()),'per_cell_limit':limit,'last_repository':r['full_name'],'executor_sha256':self.script_hash});print('validated',len(records),'eligible',len(good),flush=True)
    return len(good)<1000
   def settle(r,result,error_type):
    evidence={'provenance':self.provenance,'github_id':r['id'],'repository':r['full_name'],'disposition':'speculative_not_selected','result':result,'error_type':error_type,'settled_at':datetime.datetime.now(UTC).isoformat()}
    with (self.root/'speculative_validation.jsonl').open('a') as f:f.write(json.dumps(evidence)+'\n')
   stats=ordered_parallel(todo,worker,commit,workers=24,lookahead=32,settle=settle,stop=self.api.stop);atomic(self.root/'parallel_settlement.json',stats)
   if len(good)>=1000:self.export(good[:1000],records,pool,total);return
   if len(pool)==seen_limit:
    if any(d['status']=='validation_pending_retry' for d in records.values()):raise Retryable('Candidate frame exhausted with transient validations pending; resume to retry')
    raise Blocked('Entire bounded search scope exhausted below target; no partial corpus labeled final')
   seen_limit=len(pool);limit*=2;pool,total=self.acquire(limit)
 def export(self,selected,records,pool,total):
  if len(selected)!=1000 or len({r['github_id'] for r in selected})!=1000:raise Blocked('Final distinct-count invariant failed')
  benchmark=self.root.parent/'sdg_research/SDG_Research/fixed_all_repository_list.csv';known={row['repository'].strip().lower() for row in csv.DictReader(benchmark.open())}
  probabilities={r['id']:r['_candidate_probability'] for r in pool}
  for d in selected:
   d['candidate_probability_at_validation']=d['candidate_probability'];d['candidate_probability']=probabilities[d['github_id']];d['known_oss4sg_overlap']=d['repository'].lower() in known;d['registry_status']='not_checked; benchmark absence is not verified negative'
  tmp=self.root/'corpus.jsonl.tmp'
  with tmp.open('w') as f:
   for d in selected:f.write(json.dumps(d)+'\n')
  tmp.replace(self.root/'corpus.jsonl')
  fields=['repository','github_id','language_group','star_band','age_band','history_days','history_start','actual_development_span_days','commit_count','closed_including_merged_pr_count','eligible_contributor_lower_bound','known_oss4sg_overlap','candidate_probability','checked_at']
  tmp=self.root/'corpus.csv.tmp'
  with tmp.open('w') as f:w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(selected)
  tmp.replace(self.root/'corpus.csv');coverage=collections.Counter((d['language_group'],d['star_band'],d['age_band']) for d in selected)
  atomic(self.root/'summary.json',{'provenance':self.provenance,'selected':1000,'validated_distinct':len(records),'candidate_pool_distinct':len(pool),'search_frame_observed_count':total,'exclusion_reasons':dict(collections.Counter(reason for d in records.values() for reason in d.get('reasons',[]))),'pending_retry':sum(d['status']=='validation_pending_retry' for d in records.values()),'coverage':[{'language_group':k[0],'star_band':k[1],'age_band':k[2],'count':v} for k,v in sorted(coverage.items())],'known_oss4sg_overlaps':[d['repository'] for d in selected if d['known_oss4sg_overlap']],'license_osi_confirmed':sum(d['license_osi_confirmed'] for d in selected)})

def main():
 parser=argparse.ArgumentParser();parser.add_argument('--run-reviewed',action='store_true');args=parser.parse_args()
 if not args.run_reviewed:raise SystemExit('Pass --run-reviewed to start collection; no requests were made')
 config=read(ROOT/'config.json')
 if not config:raise SystemExit('Missing fixed config')
 from parallel_runtime import ConcurrentGitHub
 prior=read(ROOT/'quota_checkpoint.json') or {}
 api=ConcurrentGitHub(ROOT,credential_provider(),Retryable,Blocked,atomic,initial_quotas=prior.get('resources',{}),initial_state=prior);collector=Collector(ROOT,config,api)
 try:collector.select()
 except (Retryable,Blocked) as error:
  atomic(ROOT/'paused_status.json',{'reason':str(error),'at':datetime.datetime.now(UTC).isoformat(),'checkpoint_preserved':True});raise SystemExit(str(error)) from None
 finally:api.close()
if __name__=='__main__':main()
