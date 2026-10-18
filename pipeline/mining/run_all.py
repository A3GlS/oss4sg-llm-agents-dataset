"""Resume the saved frame to exhaustion; retain original eligibility and sample order."""
import collections, concurrent.futures, datetime, fcntl, hashlib, json, math, os, random, shutil, time
import collect as c
from parallel_runtime import ConcurrentGitHub, PersistentTransport

def ordering(pool, seed):
 rng=random.Random(seed)
 for r in sorted(pool,key=lambda r:r['id']):r['_priority']=-math.log(max(rng.random(),1e-15))*r['_candidate_probability']
 pool.sort(key=lambda r:r['_priority']);cells=collections.defaultdict(list)
 for r in pool:cells[tuple(r['_proxy_cell'])].append(r)
 prefix=[cells[cell][j] for j in range(12) for cell in sorted(cells) if j<len(cells[cell])];ids={r['id'] for r in prefix}
 return prefix+[r for r in pool if r['id'] not in ids]

def main():
 root=c.ROOT;lock=(root/'all_candidates.lock').open('w');fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 backup=root/'before_all_candidates'
 if not backup.exists():
  backup.mkdir()
  for name in ['checkpoint.json','quota_checkpoint.json','run_manifest.json','validation.jsonl','corpus.jsonl','corpus.csv','summary.json']:
   if (root/name).exists():shutil.copy2(root/name,backup/name)
 tokens=c.credential_provider();prior=c.read(root/'quota_checkpoint.json') or {}
 # Respect an existing integration-wide secondary cooldown before probing.
 while time.time()<prior.get('global_resume_at',0):time.sleep(min(30,prior['global_resume_at']-time.time()))
 transport=PersistentTransport();ids=[];quotas={}
 for i,token in enumerate(tokens):
  headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json','User-Agent':'OSS-research-corpus-collector'}
  status,_,user=transport.send('/user',None,headers)
  if status!=200 or not isinstance(user.get('id'),int):raise c.Blocked('Credential '+str(i+1)+' failed identity verification; status '+str(status))
  ids.append(user['id']);status,_,rates=transport.send('/rate_limit',None,headers)
  if status!=200:raise c.Blocked('Quota preflight failed; status '+str(status))
  for resource in ['core','graphql']:
   q=rates['resources'][resource];quotas[str(i+1)+':'+resource]={'remaining':q['remaining'],'reset':q['reset']}
 if len(set(ids))!=len(tokens):raise c.Blocked('Credentials do not represent four independent accounts')
 transport.close();api=ConcurrentGitHub(root,tokens,c.Retryable,c.Blocked,c.atomic,initial_quotas=quotas,initial_state=prior);api.per_account_inflight=6
 collector=c.Collector(root,c.read(root/'config.json'),api);records=collector.load_validations();saved=c.read(root/'candidate_pool.json')
 if saved['provenance']!=collector.provenance:raise c.Blocked('Candidate provenance mismatch')
 pool=ordering(saved['items'],collector.seed);poolids={r['id'] for r in pool}
 if len(poolids)!=len(pool) or not set(records)<=poolids:raise c.Blocked('Distinct candidate invariant failed')
 baseline=sum(r['status']!='validation_pending_retry' for r in records.values());started=time.time()
 c.atomic(root/'all_run_manifest.json',{'pid':os.getpid(),'started_epoch':started,'baseline_resolved':baseline,'candidate_count':len(pool),'initial_quotas':quotas,'provenance':collector.provenance,'workers':32,'per_account_resource_inflight':6,'runner_sha256':hashlib.sha256(__file__.encode()+open(__file__,'rb').read()).hexdigest()})
 print('STARTED',os.getpid(),'baseline',baseline,'remaining',len(pool)-baseline,'quotas',json.dumps(quotas),flush=True)
 def worker(r):
  try:return collector.validate(r)
  except c.Retryable as e:return {'provenance':collector.provenance,'github_id':r['id'],'repository':r['full_name'],'status':'validation_pending_retry','reasons':[],'error':str(e),'checked_at':datetime.datetime.now(c.UTC).isoformat()}
 def checkpoint(status):
  counts=collections.Counter(r['status'] for r in records.values());resolved=counts['eligible']+counts['excluded']
  obj={'pid':os.getpid(),'status':status,'provenance':collector.provenance,'candidate_count':len(pool),'validated_distinct':len(records),'resolved_distinct':resolved,'eligible':counts['eligible'],'excluded':counts['excluded'],'pending_retry':counts['validation_pending_retry'],'unattempted':len(pool)-len(records),'newly_resolved':resolved-baseline,'elapsed_seconds':round(time.time()-started,2),'updated_at':datetime.datetime.now(c.UTC).isoformat()}
  c.atomic(root/'all_checkpoint.json',obj);return obj
 try:
  for attempt in range(3):
   todo=iter(r for r in pool if r['id'] not in records or records[r['id']]['status']=='validation_pending_retry')
   with concurrent.futures.ThreadPoolExecutor(max_workers=32) as executor:
    pending={}
    def fill():
     while len(pending)<64:
      r=next(todo,None)
      if r is None:break
      pending[executor.submit(worker,r)]=r
    fill()
    while pending:
     done,_=concurrent.futures.wait(pending,return_when=concurrent.futures.FIRST_COMPLETED)
     for future in done:
      r=pending.pop(future);result=future.result()
      if result['github_id']!=r['id'] or result['provenance']!=collector.provenance:raise c.Blocked('Validation identity/provenance mismatch')
      collector.append_validation(result);records[r['id']]=result
      print(json.dumps(checkpoint('running')),flush=True)
     fill()
   if not any(r['status']=='validation_pending_retry' for r in records.values()):break
   time.sleep(60*(attempt+1))
  # Deterministic frame order, independent of worker completion order. Never overwrite the original sample.
  with (root/'all_eligibility.jsonl.tmp').open('w') as f:
   for r in pool:f.write(json.dumps(records[r['id']])+'\n')
  (root/'all_eligibility.jsonl.tmp').replace(root/'all_eligibility.jsonl')
  eligible=[records[r['id']] for r in pool if records[r['id']]['status']=='eligible']
  c.atomic(root/'sample_1000_ids.json',{'provenance':collector.provenance,'selection':'first eligible in original seeded frame order','github_ids':[r['github_id'] for r in eligible[:1000]],'final':not any(r['status']=='validation_pending_retry' for r in records.values())})
  print(json.dumps(checkpoint('complete' if not any(r['status']=='validation_pending_retry' for r in records.values()) else 'pending_retries_preserved')),flush=True)
 except BaseException:
  checkpoint('failed_checkpoint_preserved');raise
 finally:api.close()

if __name__=='__main__':main()
