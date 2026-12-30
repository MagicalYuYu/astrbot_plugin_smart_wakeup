"""Run actual plugin method inside AstrBot4.30.5 actual PipelineScheduler with real SDK events."""
import asyncio,sys,types
from collections import Counter
from unittest.mock import Mock
from astrbot.core.platform import AstrMessageEvent
from astrbot.core.platform.astrbot_message import AstrBotMessage,MessageMember
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.message.components import Plain
from astrbot.core.pipeline.scheduler import PipelineScheduler
from data.plugins.astrbot_plugin_smart_wakeup.main import LingxiPlugin
def event(uid,group="G"):
 m=AstrBotMessage();m.type=MessageType.GROUP_MESSAGE;m.self_id="synthetic-bot";m.session_id=group;m.group_id=group;m.message_id="synthetic-"+uid;m.sender=MessageMember(uid,uid);m.message=[Plain("synthetic")];m.message_str="synthetic";m.raw_message=None
 return AstrMessageEvent("synthetic",m,PlatformMetadata(name="aiocqhttp",description="synthetic",id="test"),group)
async def go(mode):
 ready,release=asyncio.Event(),asyncio.Event()
 async def evaluate(g,e,m,s):e.is_at_or_wake_command=True
 p=types.SimpleNamespace(_debounce_states={},_msg_buffer={},_stats=Counter(),_calc_debounce_wait=lambda *a:.001,_debug=Mock(),_aggregate_messages=lambda *a:"synthetic",_evaluate_debounced_messages=evaluate)
 class DebounceStage:
  async def process(self,e):await LingxiPlugin._debounce_message(p,e)
 class DownstreamLLMStage:
  async def process(self,e):
   if e.get_sender_id()=="A":ready.set();await release.wait()
 sched=object.__new__(PipelineScheduler);sched.stages=[DebounceStage(),DownstreamLLMStage()]
 a=asyncio.create_task(sched._process_stages(event("A")))
 await asyncio.wait_for(ready.wait(),1)
 await asyncio.wait_for(asyncio.create_task(sched._process_stages(event("B"))),1)
 release.set();await asyncio.gather(a,return_exceptions=True)
 assert a.cancelled()==(mode=="baseline"),a.cancelled()
 if mode=="fixed":assert p._debounce_states["G"].timer_task is None
 print("ACTUAL SDK PIPELINE",mode,"first_cancelled",a.cancelled(),"debounce_cancelled",p._stats["debounce_cancelled"])
asyncio.run(go(sys.argv[1]))
