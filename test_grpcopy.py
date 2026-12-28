"""Full .grpcopy test battery — run under any Telethon/Python combo.

Usage:  API_ID=1 API_HASH=x python3 test_grpcopy.py

NOTE: when switching Telethon versions, delete copybot_session.session first —
a newer Telethon upgrades its schema and the older one can't read it back
(the file is empty/gitignored; importing bot.py recreates it).

Spec under test:
  .grpcopy <first-msg-link> <last-msg-link> <dest-link>
  - first/last = t.me/c/<chat>/<topic>/<msg> (or <chat>/<msg> = General)
  - both must be same chat + same topic, start <= end
  - dest = t.me/c/<chat>[/<topic-id>]  (topic id = the destination topic)
  - copies the inclusive range one message at a time, skips deleted,
    ignores ids belonging to other topics, never creates groups/topics.
"""
import asyncio, re, time, datetime, inspect, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from telethon.tl import functions as F, types as t
import telethon, bot

print(f"--- telethon {telethon.__version__} ---")
HERE = os.path.dirname(os.path.abspath(__file__))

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
dst = t.Channel(id=6023718302, title="Dest Group", photo=t.ChatPhotoEmpty(),
                date=NOW, access_hash=222, megagroup=True, forum=True)
r1 = bot._forum_request("GetForumTopicsRequest", src,
                        offset_date=None, offset_id=0, offset_topic=0, limit=100)
r2 = bot._forum_request("CreateForumTopicRequest", src,
                        title="News", icon_color=0xe17076, icon_emoji_id=536)
assert len(bytes(r1)) > 0 and len(bytes(r2)) > 0
F.channels.CreateChannelRequest(title="x", about="", megagroup=True, forum=True)
print("2. _forum_request construct + serialize OK")

# 2b. _list_forum_topics — the REAL paging code, requests serialized for real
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
assert [tt.id for tt in got_topics] == list(range(1, 104)), "paging lost/duplicated topics"
assert len(ptc.calls) == 2
first, second = ptc.calls
assert first.offset_id == 0 and first.offset_topic == 0 and first.offset_date is None
assert second.offset_topic == 100 and second.offset_id == page1[-1].top_message
ptc2 = PagedTC([page2])
assert len(asyncio.run(bot._list_forum_topics(ptc2, src))) == 3 and len(ptc2.calls) == 1
print("2b. _list_forum_topics paging + serialization OK")

# 3. unit helpers: link parsing, topic membership, old-flow removal, label
assert bot._parse_tme_c("https://t.me/c/4366959986/5681/5682") == [4366959986, 5681, 5682]
assert bot._parse_tme_c("t.me/c/4366959986/5682") == [4366959986, 5682]
assert bot._parse_tme_c("t.me/c/6023718302") == [6023718302]
assert bot._parse_tme_c("t.me/c/6023718302/") == [6023718302]
assert bot._parse_tme_c("junk") is None
assert bot._parse_tme_c("t.me/c/abc/1") is None
assert bot._parse_tme_c("https://t.me/someuser/5") is None          # public link
assert bot._parse_tme_c("t.me/c/1/2/3/4/5") == [1, 2, 3, 4, 5]      # len tolerated

# old auto-create-group flow must be gone entirely
for gone in ("_parse_group_ref", "_resolve_group", "_scan_group_topics",
             "_grpcopy_topic_of", "_peer_id_of"):
    assert not hasattr(bot, gone), f"{gone} should have been deleted"
print("3a. link parsing + old-flow helpers removed OK")

def hm(i, rid=None, top=None, text="x"):
    m = t.Message(id=i, peer_id=t.PeerChannel(1), date=NOW, message=text)
    if rid is not None or top is not None:
        m.reply_to = t.MessageReplyHeader(reply_to_msg_id=rid, reply_to_top_id=top)
    return m

assert bot._msg_in_topic(hm(7), 7) is True                    # topic root itself
assert bot._msg_in_topic(hm(9), 1) is True                    # no reply -> General
assert bot._msg_in_topic(hm(9), 7) is False                   # no reply -> not a topic
assert bot._msg_in_topic(hm(9, top=7), 7) is True             # in topic 7
assert bot._msg_in_topic(hm(9, top=7), 12) is False           # other topic
assert bot._msg_in_topic(hm(9, rid=7), 7) is True             # plain reply to root
assert bot._msg_in_topic(hm(9, rid=99), 1) is True            # plain reply -> General
assert bot._msg_in_topic(hm(9, rid=99), 7) is False
assert bot._msg_in_topic(hm(9, rid=99, top=99), 7) is False   # top wins over rid
print("3b. _msg_in_topic cases OK")

assert isinstance(bot._reply_to_field(42), t.InputReplyToMessage)
assert bot._reply_to_field(None) is None
from progress_ui.renderer import render_copy_progress
from progress_ui import Spinner
x = render_copy_progress(spinner=Spinner(), mode="download", job_key="k",
                         current_msg=5, total=10, downloaded=1, uploaded=1,
                         skipped=0, errors=0, label="5682..5686 → topic 2 “Support”")
assert "5682..5686 → topic 2" in x and x.startswith("<pre>")
handlers = [getattr(fn, "__qualname__", "") for fn, _ in bot.client.list_event_handlers()]
assert any("handle_grpcopy" in h for h in handlers)
print("3c. unit helpers + handler registration OK")

# 3d. the shipped decorator pattern parses the 3-argument command
src_txt = open(os.path.join(HERE, "bot.py"), encoding="utf-8").read()
pm = re.search(r'pattern=r"(\\\.grpcopy[^"]*)"', src_txt)
assert pm, "grpcopy pattern not found in bot.py"
GP = re.compile(pm.group(1))
m = GP.match(".grpcopy https://t.me/c/1/2/3 https://t.me/c/1/2/4 https://t.me/c/9/2")
assert m and m.group(1).split() == ["https://t.me/c/1/2/3",
                                   "https://t.me/c/1/2/4", "https://t.me/c/9/2"]
assert GP.match(".grpcopy").group(1) is None
print("3d. shipped .grpcopy pattern OK")

# 4. state factory
tot = {"downloaded": 0, "uploaded": 0, "skipped": 0, "errors": 0}
st = bot._grpcopy_state("grpT", -1, -2, 10, 20, 7, 99, "L", tot, time.time())
assert st["start_msg_id"] == 10 and st["end_msg_id"] == 20 and st["total"] == 11
assert st["_only_topic"] == 7 and "_topic_filter" not in st
assert st["reply_to"] == 99 and st["label"] == "L" and st["src"] == "-1"
print("4. _grpcopy_state factory OK")

# 5. loop: _only_topic filtering + reply_to threading + deleted skip + legacy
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

# range 10..20 in source topic 7:
#   in-topic (top=7): 10, 11, 13, 18, 20 + 19 (plain reply to root 7)
#   foreign:  12, 14 (other topic) + 17 (General, no reply)
#   deleted:  15, 16 (absent from the store)
loop_msgs = {i: hm(i, text=f"m{i}") for i in range(1, 41)}
for i in (10, 11, 13, 18, 20): loop_msgs[i] = hm(i, top=7, text=f"m{i}")
for i in (12, 14): loop_msgs[i] = hm(i, top=12, text=f"m{i}")
loop_msgs[19] = hm(19, rid=7, text="m19")
del loop_msgs[15], loop_msgs[16]
tc = FakeTC(loop_msgs); stt = FakeStatus()
state = bot._grpcopy_state("grpT", -1, -2, 10, 20, 7, 99,
                           "10..20 → topic 99", tot, time.time())
asyncio.run(bot._loop_pvtcopydl(state, "SRC", "DST", stt, tc))
sent_texts = [s[1] for s in tc.sent]
assert sent_texts == ["m10", "m11", "m13", "m18", "m19", "m20"], sent_texts
assert all(s[2] == 99 for s in tc.sent), tc.sent          # reply_to threaded everywhere
assert state["skipped"] == 2, state["skipped"]            # 15, 16 deleted
assert state.get("_foreign") == 3, state.get("_foreign")  # 12, 14, 17 not counted
assert state["downloaded"] == 0 and state["uploaded"] == 6  # text: no download step
assert state["current_msg_id"] == 21
assert state["errors"] == 0
# legacy path: no topic filter, no reply target (General / non-forum)
tc2 = FakeTC({i: hm(i) for i in range(1, 6)})
st2 = bot._grpcopy_state("grpX", 1, 2, 1, 5, None, None, "",
                         tot, time.time())
asyncio.run(bot._loop_pvtcopydl(st2, "SRC", "DST", FakeStatus(), tc2))
assert [s[1] for s in tc2.sent] == ["x"] * 5
assert all(s[2] is None for s in tc2.sent) and st2["skipped"] == 0
print("5. loop topic-filter + reply_to + deleted-skip + legacy path OK")

# 6. end-to-end handle_grpcopy against a fully faked Telegram
def msg(i, text="hi", action=None, rid=None, top=None):
    m = t.Message(id=i, peer_id=t.PeerChannel(4366959986), date=NOW, message=text)
    if action is not None: m.action = action
    if rid is not None or top is not None:
        m.reply_to = t.MessageReplyHeader(reply_to_msg_id=rid, reply_to_top_id=top)
    return m

SRC_TOPICS = [topic(1, "General", 0x6fb32f), topic(5681, "Live", 0xe17076, 536)]
DST_TOPICS = [topic(1, "General", 0x6fb32f), topic(2, "Support", 0xa55ee7)]
MSG = {
    5681: msg(5681, action=t.MessageActionTopicCreate(title="Live", icon_color=0xe17076)),
    5682: msg(5682, "m1", top=5681),
    5683: msg(5683, "m2", top=5681),
    # 5684 deliberately absent -> deleted
    5685: msg(5685, "other topic", top=9999),
    5686: msg(5686, "m3", top=5681),
    5700: msg(5700, "g1"),
    5701: msg(5701, "g2"),
}

class FakeEvent:
    def __init__(self, text):
        self.pattern_match = GP.match(text)
        assert self.pattern_match, f"pattern did not match: {text!r}"
        self.sender_id, self.chat_id, self.replies = 1000, 1000, []
    async def respond(self, text, **kw):
        s = FakeStatus(); s.edits = [text]; self.replies.append(s); return s

class E2EClient(FakeTC):
    def __init__(self):
        super().__init__(MSG)
        self.created_channels, self.created_topics, self.toggled = [], [], []
        self.next_id = 500
    async def get_entity(self, x):
        if x == -1004366959986: return src
        if x == -1006023718302: return dst
        raise ValueError(f"unknown entity {x}")
    async def get_input_entity(self, e): return t.InputPeerChannel(src.id, 111)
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
            ch = getattr(req, "channel", None) or getattr(req, "peer", None)
            cid = getattr(ch, "channel_id", None)
            topics = SRC_TOPICS if cid == 4366959986 else DST_TOPICS
            class R: pass
            r = R(); r.topics = list(topics); return r
        if name in ("CreateChannelRequest", "CreateForumTopicRequest", "ToggleForumRequest"):
            raise AssertionError(f"old auto-create flow must not run: {name}")
        raise AssertionError("unexpected request: " + name)

fake = E2EClient()
bot.client, bot.ME_ID = fake, 1000

def run_cmd(text):
    ev = FakeEvent(text)
    asyncio.run(bot.handle_grpcopy(ev))
    return [e for r in ev.replies for e in r.edits]  # replies + their edits, in order

# 6a. validation errors — each must reply and start NO job
assert "usage:" in run_cmd(".grpcopy only-two-args")[0]
assert "different groups" in run_cmd(
    ".grpcopy https://t.me/c/111/5/6 https://t.me/c/222/5/7 "
    "https://t.me/c/6023718302/2")[0]
assert "different topics" in run_cmd(
    ".grpcopy https://t.me/c/4366959986/5681/5682 "
    "https://t.me/c/4366959986/999/5686 "
    "https://t.me/c/6023718302/2")[0]
assert "**after**" in run_cmd(
    ".grpcopy https://t.me/c/4366959986/5681/5686 "
    "https://t.me/c/4366959986/5681/5682 "
    "https://t.me/c/6023718302/2")[0]
assert "private message links" in run_cmd(
    ".grpcopy junk junk https://t.me/c/6023718302/2")[0]
assert "bad message-link format" in run_cmd(
    ".grpcopy https://t.me/c/4366959986 https://t.me/c/4366959986/5682 "
    "https://t.me/c/6023718302/2")[0]
assert "destination link" in run_cmd(
    ".grpcopy https://t.me/c/4366959986/5681/5682 "
    "https://t.me/c/4366959986/5681/5686 junk")[0]
assert "cannot resolve destination" in run_cmd(
    ".grpcopy https://t.me/c/4366959986/5681/5682 "
    "https://t.me/c/4366959986/5681/5686 "
    "https://t.me/c/999888777/2")[0]
assert "topic 4044 does not exist" in run_cmd(
    ".grpcopy https://t.me/c/4366959986/4044/5682 "
    "https://t.me/c/4366959986/4044/5686 "
    "https://t.me/c/6023718302/2")[0]
assert "topic 77 does not exist" in run_cmd(
    ".grpcopy https://t.me/c/4366959986/5681/5682 "
    "https://t.me/c/4366959986/5681/5686 "
    "https://t.me/c/6023718302/77")[0]
assert not fake.sent and not fake.created_channels and not fake.created_topics
assert "grp4366959986" not in bot.ACTIVE_DL_JOBS
print("6a. validation errors OK (no jobs, no requests, nothing sent)")

# 6b. happy path: topic 5681 msgs 5682..5686 -> dest group topic 2
reps = run_cmd(
    ".grpcopy https://t.me/c/4366959986/5681/5682 "
    "https://t.me/c/4366959986/5681/5686 "
    "https://t.me/c/6023718302/2")
assert "5682..5686" in reps[0] and "topic 2" in reps[0], reps[0]
assert fake.sent == [(501, "m1", 2), (502, "m2", 2), (503, "m3", 2)], fake.sent
last = reps[-1]
assert "copy complete" in last, last
assert "DL: 0" in last and "UL: 3" in last, last   # text: no download step
assert "skip: 1" in last and "err: 0" in last, last   # 5684 deleted; 5685 NOT skipped
assert "grp4366959986" not in bot.ACTIVE_DL_JOBS
assert "grp4366959986" not in bot.ACTIVE_DL_STATES
assert not bot._job_meta_path("grp4366959986").exists()
print("6b. E2E topic->topic copy OK (inclusive, deleted skipped, foreign ignored)")

# 6c. General -> General: 2-segment source links, bare destination link
reps = run_cmd(
    ".grpcopy https://t.me/c/4366959986/5700 "
    "https://t.me/c/4366959986/5701 "
    "https://t.me/c/6023718302")
assert fake.sent[-2:] == [(504, "g1", None), (505, "g2", None)], fake.sent
assert "copy complete" in reps[-1], reps[-1]
assert not fake.created_channels and not fake.created_topics
assert "grp4366959986" not in bot.ACTIVE_DL_JOBS
print("6c. E2E General->General OK (no reply target, no group/topic creation)")
print(f"ALL TESTS PASSED ON TELETHON {telethon.__version__}")
