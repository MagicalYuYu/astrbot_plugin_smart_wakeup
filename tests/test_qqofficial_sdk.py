import asyncio
from botpy.message import GroupMessage,C2CMessage
from astrbot.core.platform.sources.qqofficial.qqofficial_platform_adapter import QQOfficialPlatformAdapter
from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import QQOfficialMessageEvent
from astrbot.core.platform.message_type import MessageType
from astrbot.core.platform.platform_metadata import PlatformMetadata
from astrbot.core.message.components import At,Reply
async def parse_group(mid,group,force=False,reference=None,mentions=None,content='synthetic'):
    m=GroupMessage(None,'synthetic-event',dict(id=mid,content=content,author={'member_openid':'synthetic-member'},group_openid=group,message_reference=reference or {},mentions=mentions or []))
    abm=await QQOfficialPlatformAdapter._parse_from_qqofficial(m,MessageType.GROUP_MESSAGE,force_group_mention=force)
    ev=QQOfficialMessageEvent(abm.message_str,abm,PlatformMetadata(name='qq_official',description='synthetic',id='synthetic-qq'),group,None)
    return ev
async def go():
    targeted=await parse_group('m1','test-g',force=True)
    passive=await parse_group('m2','test-g')
    foreign=await parse_group('m3','other-g')
    quoted=await parse_group('m4','test-g',reference={'message_id':'old-msg'})
    pm=C2CMessage(None,'synthetic-event',dict(id='p1',content='synthetic',author={'user_openid':'synthetic-user'}))
    am=await QQOfficialPlatformAdapter._parse_from_qqofficial(pm,MessageType.FRIEND_MESSAGE)
    private=QQOfficialMessageEvent(am.message_str,am,PlatformMetadata(name='qq_official',description='synthetic',id='synthetic-qq'),'synthetic-user',None)
    assert targeted.get_sender_id()=='synthetic-member'
    assert targeted.get_group_id()=='test-g'
    assert targeted.message_obj.message_id=='m1'
    assert any(isinstance(c,At) and c.qq==targeted.get_self_id() for c in targeted.get_messages())
    assert not any(isinstance(c,At) for c in passive.get_messages())
    assert any(isinstance(c,Reply) and c.id=='old-msg' for c in quoted.get_messages())
    assert private.get_sender_id()=='synthetic-user' and not private.get_group_id()
    print('PASS actual QQOfficial GroupMessage + C2CMessage + AstrMessageEvent, mention/plain/reply/id checks')
asyncio.run(go())
