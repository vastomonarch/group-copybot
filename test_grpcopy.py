"""Full .grpcopy test battery — run under any Telethon/Python combo.

Usage:  API_ID=1 API_HASH=x python3 test_grpcopy.py
"""
import asyncio, re, time, datetime, inspect, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from telethon.tl import functions as F, types as t
import telethon, bot

print(f"--- telethon {telethon.__version__} ---")

# 1. TL APIs present in SOME namespace (channels on 1.36, messages on 1.46)
for name in ("GetForumTopicsRequest", "CreateForumTopicRequest"):
    assert hasattr(F.messages, name) or hasattr(F.channels, name), name
assert hasattr(F.channels, "ToggleForumRequest")
assert hasattr(t, "InputReplyToMessage")
assert "forum" in inspect.signature(F.channels.CreateChannelRequest.__init__).parameters
print("1. TL APIs OK (namespace-agnostic lookup)")

# 2. _forum_request builds + serializes on this version
NOW = datetime.datetime.now()
src = t.Channel(id=4366959986, title="Movie Hub", photo=t.ChatPhotoEmpty(),
                date=NOW, access_hash=111, megagroup=True, forum=True)
r1 = bot._forum_request("GetForumTopicsRequest", src,
                        offset_date=None, offset_id=0, offset_topic=0, limit=100)
r2 = bot._forum_request("CreateForumTopicRequest", src,
                        title="News", icon_color=0xe17076, icon_emoji_id=536)
assert len(bytes(r1)) > 0 and len(bytes(r2)) > 0
F.channels.CreateChannelRequest(title="x", about="", megagroup=True, forum=True)
print("2. _forum_request construct + serialize OK")

# 3. unit helpers
assert bot._parse_group_ref("4366959986") == -1004366959986
assert bot._parse_group_ref("https://t.me/c/3854998856/12") == -1003854998856
assert bot._parse_group_ref("junk") is None
assert isinstance(bot._reply_to_field(42), t.InputReplyToMessage)
assert bot._reply_to_field(None) is None
from progress_ui.renderer import render_copy_progress
from progress_ui import Spinner
x = render_copy_progress(spinner=Spinner(), mode="download", job_key="k",
                         current_msg=5, total=10, downloaded=1, uploaded=1,
                         skipped=0, errors=0, label="topic 1/3 · News")
assert "topic 1/3 · News" in x and x.startswith("<pre>")
handlers = [getattr(fn, "__qualname__", "") for fn, _ in bot.client.list_event_handlers()]
assert any("handle_grpcopy" in h for h in handlers)
print("3. unit helpers + handler registration OK")

# 4. loop: topic filter + reply_to threading + legacy path
class FakeStatus:
    def __init__(self): self.edits = []; self.id = 4242
    async def edit(self, text, **kw): self.edits.append(text); return self

class FakeTC:
    def __init__(self, msgs): self.msgs = dict(msgs); self.sent = []; self._sid = 900
    async def get_messages(self, peer, ids=None, **kw):
        if ids is None: return list(self.msgs.values())
        if isinstance(ids, int): ids = [ids]
        return [self.msgs.get(i) for i in ids]
    async def send_message(self, entity=None, message=None, reply_to=None, **kw):
        self._sid += 1
        m = t.Message(id=self._sid, peer_id=t.PeerChannel(2), date=None, message=message)
        self.msgs[self._sid] = m
        self.sent.append((self._sid, message, reply_to)); return m

def mkmsg(i): return t.Message(id=i, peer_id=t.PeerChannel(1), date=None, message="hello")

ids = list(range(5, 101, 5))
tc = FakeTC({i: mkmsg(i) for i in range(1, 121)}); st = FakeStatus()
state = bot._grpcopy_state("grpT", -1, -2, ids, 7, "topic 1/2 · News",
                           {"downloaded":0,"uploaded":0,"skipped":0,"errors":0}, time.time())
asyncio.run(bot._loop_pvtcopydl(state, "SRC", "DST", st, tc))
assert state["current_msg_id"] == 101 and len(tc.sent) == 20
assert all(s[2] == 7 for s in tc.sent) and state["uploaded"] == 20 and state["errors"] == 0
assert state["skipped"] == 0 and any("News" in e for e in st.edits)
tc2 = FakeTC({i: mkmsg(i) for i in range(1, 6)})
st2 = bot._grpcopy_state("grpX", 1, 2, [1,2,3,4,5], None, "",
                         {"downloaded":0,"uploaded":0,"skipped":0,"errors":0}, time.time())
st2.pop("_topic_filter"); st2.pop("reply_to")
asyncio.run(bot._loop_pvtcopydl(st2, "SRC", "DST", FakeStatus(), tc2))
assert len(tc2.sent) == 5 and all(s[2] is None for s in tc2.sent)
print("4. loop topic-filter + reply_to + legacy path OK")

# 5. end-to-end handle_grpcopy against a fully faked Telegram
def msg(i, text="hi", action=None, rid=None, top=None):
    m = t.Message(id=i, peer_id=t.PeerChannel(4366959986), date=NOW, message=text)
    if action is not None: m.action = action
    if rid is not None or top is not None:
        m.reply_to = t.MessageReplyHeader(reply_to_msg_id=rid, reply_to_top_id=top)
    return m

def topic(tid, title, color, emoji=None):
    # ForumTopic's field set differs across TL layers — pass only what this
    # Telethon's constructor accepts.
    kw = dict(id=tid, date=NOW, peer=t.PeerChannel(4366959986), title=title,
              icon_color=color, icon_emoji_id=emoji, top_message=tid,
              read_inbox_max_id=0, read_outbox_max_id=0, unread_count=0,
              unread_mentions_count=0, unread_reactions_count=0,
              unread_poll_votes_count=0, from_id=t.PeerUser(1),
              notify_settings=t.PeerNotifySettings())
    ok = set(inspect.signature(t.ForumTopic.__init__).parameters)
    return t.ForumTopic(**{k: v for k, v in kw.items() if k in ok})

TOPICS = [topic(1, "General", 0x6fb32f), topic(7, "News", 0xe17076, 536),
          topic(12, "Movies", 0xa55ee7)]

# 5b. _list_forum_topics — the REAL paging code, requests serialized for real
#     (the offset_id=None bug showed up as struct.error only at send time)
class PagedTC:
    def __init__(self, pages): self.pages = list(pages); self.calls = []
    async def __call__(self, req):
        assert len(bytes(req)) > 0, "topic-list request must serialize"
        self.calls.append(req)
        class R: pass
        r = R(); r.topics = self.pages.pop(0) if self.pages else []
        return r

page1 = [topic(i, f"T{i}", 0x111111) for i in range(1, 101)]   # full page -> must page on
page2 = [topic(i, f"T{i}", 0x111111) for i in range(101, 104)]
ptc = PagedTC([page1, page2])
got_topics = asyncio.run(bot._list_forum_topics(ptc, src))
assert [t.id for t in got_topics] == list(range(1, 104)), "paging lost/duplicated topics"
assert len(ptc.calls) == 2
first, second = ptc.calls
assert first.offset_id == 0 and first.offset_topic == 0 and first.offset_date is None
assert second.offset_topic == 100 and second.offset_id == page1[-1].top_message
ptc2 = PagedTC([page2])
assert len(asyncio.run(bot._list_forum_topics(ptc2, src))) == 3 and len(ptc2.calls) == 1
print("2b. _list_forum_topics paging + serialization OK")
MSG = {
    1:  msg(1, action=t.MessageActionChatCreate(title="g", users=[1])),
    3:  msg(3, "general one"),
    5:  msg(5, "news one",   rid=7),
    7:  msg(7, action=t.MessageActionTopicCreate(title="News", icon_color=0xe17076)),
    8:  msg(8, "general two"),
    10: msg(10, "general three", rid=1),
    12: msg(12, action=t.MessageActionTopicCreate(title="Movies", icon_color=0xa55ee7)),
    13: msg(13, "movies one",  rid=12),
    15: msg(15, "general four"),
    16: msg(16, "news two",    rid=7),
    18: msg(18, "movies two",  top=12, rid=16),
    19: msg(19, "general five"),
}

class FakeEvent:
    def __init__(self, text):
        self.pattern_match = re.match(r"\.grpcopy(?:\s+(\S+))?", text)
        self.sender_id, self.chat_id, self.replies = 1000, 1000, []
    async def respond(self, text, **kw):
        s = FakeStatus(); s.edits = [text]; self.replies.append(s); return s

class E2EClient(FakeTC):
    def __init__(self):
        super().__init__(MSG)
        self.created_channels, self.created_topics, self.toggled = [], [], []
        self.next_id = 500
    async def get_entity(self, x): return src
    async def get_input_entity(self, e): return t.InputPeerChannel(src.id, 111)
    async def iter_messages(self, entity, reverse=False, **kw):
        for i in sorted(MSG): yield MSG[i]
    async def send_message(self, entity=None, message=None, reply_to=None, **kw):
        self.next_id += 1
        m = t.Message(id=self.next_id, peer_id=t.PeerChannel(999), date=NOW, message=message)
        self.msgs[self.next_id] = m
        self.sent.append((self.next_id, message, reply_to)); return m
    async def __call__(self, req):
        name = type(req).__name__
        if name == "GetForumTopicsRequest":
            assert len(bytes(req)) > 0, "topic-list request must serialize"
            assert req.offset_id == 0 and req.offset_topic == 0, \
                f"first page must use int offsets, got {req.offset_id}/{req.offset_topic}"
            class R: pass
            r = R(); r.topics = list(TOPICS); return r
        if name == "CreateChannelRequest":
            self.created_channels.append(req)
            dst = t.Channel(id=999, title=req.title, photo=t.ChatPhotoEmpty(), date=NOW,
                            access_hash=222, megagroup=True, forum=req.forum)
            class R: pass
            r = R(); r.chats = [dst]; return r
        if name == "CreateForumTopicRequest":
            self.created_topics.append(req)
            self.next_id += 1
            m = t.Message(id=self.next_id, peer_id=t.PeerChannel(999), date=NOW, message=None)
            self.msgs[self.next_id] = m
            class R: pass
            r = R(); r.messages = [m]; return r
        if name == "ToggleForumRequest":
            self.toggled.append(req); return None
        raise AssertionError("unexpected request: " + name)

fake = E2EClient()
bot.client, bot.ME_ID = fake, 1000
ev = FakeEvent(".grpcopy 4366959986")
asyncio.run(bot.handle_grpcopy(ev))

assert len(fake.created_channels) == 1, [r for r in ev.replies]
cc = fake.created_channels[0]
assert cc.title == "Movie Hub #OG" and cc.megagroup and cc.forum, cc.title
assert not fake.toggled
assert [(r.title, r.icon_color, r.icon_emoji_id) for r in fake.created_topics] == \
       [("News", 0xe17076, 536), ("Movies", 0xa55ee7, None)], fake.created_topics
expected = [("general one", 1), ("general two", 1), ("general three", 1),
            ("general four", 1), ("general five", 1),
            ("news one", 501), ("news two", 501),
            ("movies one", 502), ("movies two", 502)]
got = [(s[1], s[2]) for s in fake.sent]
assert got == expected, "\ngot:      %s\nexpected: %s" % (got, expected)
last = ev.replies[-1].edits[-1]
assert "group copy complete" in last and "Movie Hub #OG" in last, last
assert "topics: 3" in last and "messages: 12" in last, last
assert "grp4366959986" not in bot.ACTIVE_DL_JOBS
assert "grp4366959986" not in bot.ACTIVE_DL_STATES
assert not bot._job_meta_path("grp4366959986").exists()
print("5. E2E handle_grpcopy OK (group created, topics identical, 9 msgs in order)")
print(f"ALL TESTS PASSED ON TELETHON {telethon.__version__}")
