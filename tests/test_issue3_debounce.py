"""Independent deterministic reproducer, no AstrBot server/account/chat/LLM."""
import ast,asyncio,time,sys,pathlib
from collections import Counter
from dataclasses import dataclass
from types import SimpleNamespace as NS
from unittest.mock import Mock
def load(path):
 tree=ast.parse(pathlib.Path(path).read_text(encoding="utf-8-sig"))
 state,=(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name=="DebounceState")
 fn,=(x for x in ast.walk(tree) if isinstance(x,ast.AsyncFunctionDef) and x.name=="_debounce_message")
 env=dict(ast=ast,asyncio=asyncio,time=time,dataclass=dataclass,logger=Mock(),AstrMessageEvent=NS)
 exec(compile(ast.Module([state,fn],type_ignores=[]),str(path),"exec"),env)
 return env["_debounce_message"]
def event(group,uid,text="synthetic"):
 extras={}
 return NS(message_obj=NS(group_id=group,sender=NS(user_id=uid)),get_sender_name=lambda:uid,message_str=text,set_extra=lambda k,v:extras.__setitem__(k,v),extra=extras)
def plugin(wait,evaluate):
 return NS(_debounce_states={},_msg_buffer={},_stats=Counter(),_calc_debounce_wait=wait,_debug=Mock(),_aggregate_messages=lambda messages:"|".join(x[1] for x in messages),_evaluate_debounced_messages=evaluate)
async def downstream(fn,uid2="B",group2="G",inside=False):
 ready,release=asyncio.Event(),asyncio.Event()
 async def evaluate(g,e,m,s):
  if inside and e.get_sender_name()=="A":ready.set();await release.wait()
 p=plugin(lambda *a:.001,evaluate)
 async def handle(uid,group):
  await fn(p,event(group,uid))
  if not inside and uid=="A" and group=="G" and not ready.is_set():ready.set();await release.wait()
 a=asyncio.create_task(handle("A","G"))
 await asyncio.wait_for(ready.wait(),1)
 b=asyncio.create_task(handle(uid2,group2))
 await asyncio.wait_for(b,1)
 release.set()
 await asyncio.gather(a,return_exceptions=True)
 return not a.cancelled(),p._stats["debounce_cancelled"]
async def merge_wait(fn):
 events=[]
 async def evaluate(g,e,m,s):events.append((g,e.get_sender_name(),len(m),[x[1] for x in m]))
 p=plugin(lambda *a:.05,evaluate)
 a=asyncio.create_task(fn(p,event("G","A","one")));await asyncio.sleep(.005)
 assert p._debounce_states["G"].timer_task is a
 b=asyncio.create_task(fn(p,event("G","B","two")));await asyncio.sleep(.005)
 await a
 # canceled old task's finally may execute after B stored its ownership
 assert p._debounce_states["G"].timer_task is b
 await b
 assert events==[("G","B",2,["one","two"])],events
 assert p._stats["debounce_cancelled"]==1 and p._stats["debounce_fired"]==1
 assert p._debounce_states["G"].timer_task is None and not p._debounce_states["G"].pending_messages
async def external_lifecycle(fn):
 async def evaluate(*a):raise AssertionError("canceled pending evaluated")
 for kind in ("prefix","idle_cleanup","shutdown"):
  p=plugin(lambda *a:1,evaluate);a=asyncio.create_task(fn(p,event("G","A")));await asyncio.sleep(.005);state=p._debounce_states["G"]
  if kind=="prefix":
   state.timer_task.cancel();state.pending_messages.clear()
  elif kind=="idle_cleanup":
   p._debounce_states.pop("G");state.timer_task.cancel();state.pending_messages.clear()
  else:
   state.timer_task.cancel();p._debounce_states.clear()
  await a
  assert state.timer_task is None,kind
  assert not p._stats["debounce_fired"],kind
async def evaluation_exception(fn):
 async def evaluate(*a):raise RuntimeError("synthetic judge error")
 p=plugin(lambda *a:0,evaluate);await fn(p,event("G","A"));assert p._debounce_states["G"].timer_task is None
async def zero_wait_cap(fn):
 captured=[]
 async def evaluate(g,e,m,s):captured.append(len(m))
 p=plugin(lambda *a:1,evaluate)
 tasks=[]
 for i in range(20):
  tasks.append(asyncio.create_task(fn(p,event("G",str(i),str(i)))))
  await asyncio.sleep(0)
 await asyncio.gather(*tasks)
 assert captured==[20],captured
 assert p._debounce_states["G"].timer_task is None and p._stats["debounce_cancelled"]==19
async def main():
 mode,path=sys.argv[1:]
 fn=load(path)
 results={}
 for name,uid,group,inside in [("same_group_other_actor","B","G",False),("same_actor","A","G",False),("during_judge","B","G",True),("different_group","B","H",False)]:
  results[name]=await downstream(fn,uid,group,inside)
 print(pathlib.Path(path).parent.name,results)
 if mode=="baseline":
  assert not results["same_group_other_actor"][0] and not results["same_actor"][0] and not results["during_judge"][0]
  assert results["different_group"][0]
 else:
  assert all(v==(True,0) for v in results.values()),results
  await merge_wait(fn);await external_lifecycle(fn);await evaluation_exception(fn);await zero_wait_cap(fn)
  print("PASS 4 downstream isolation cases + wait aggregation owner race + prefix/cleanup/shutdown + evaluation exception + 20-message cap")
asyncio.run(main())
