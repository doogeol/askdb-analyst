"""The related-picture mask must reach every pane, without moving a long conversation."""
import json

import pytest

from askdb import asset_visibility, chats
from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def test_picture_refresh_preserves_pages_drafts_and_newer_requests(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    store = chats.ChatStore(project)
    picture = {"id": "a" * 10, "kind": "image", "sha": "a" * 64, "caption": "회로도",
               "doc": {"source": "docs", "name": "drawing.docx"}, "sensitive": False}
    ids = []
    for n in range(3):
        cid = store.create("chat", None, f"자료 {n}")["id"]
        ids.append(cid)
        for i in range(chats.PAGE_SIZE + 1 if n == 0 else 1):
            store.append(cid, {"id": f"e{n}-{i}", "question": "도면", "text": "답", "at": "2026-01-02T00:00:00",
                               "related": [picture] if not i else []})
    with opened(project, "ask/" + ids[0]) as page:
        page.size(1780, 930)
        page.wait("document.querySelector('.entry')")
        page.evaluate(f"window.ids={json.dumps(ids)}; import('/static/app.js').then(m=>{{window.A=m.app}})")
        page.wait("A.state.chat && A.state.cid === ids[0] && A.canSplit()")
        page.evaluate("A.loadChat(A.slots()[0], A.state.chat.older)")
        page.wait("A.state.chat.entries[0].id === 'e0-0'")
        page.evaluate("A.beside(ids[1])")
        page.wait("A.slots().length === 2 && A.slots().every(s=>s.chat && s.chat.entries[0].related?.length)")
        page.evaluate("""window.left=A.slots().find(s=>s.cid===ids[0]);
          window.right=A.slots().find(s=>s.cid===ids[1]);
          Object.assign(A.tabs.cache(ids[2]),{chat:{node:{count:1},entries:[{related:['old']}]},draft:'keep'});""")
        asset_visibility.change(project, ids[0], "e0-0", picture, "output", True)
        page.evaluate("A.refreshRelated(ids[0], 'output')")
        assert page.evaluate("left.chat.entries[0].id === 'e0-0' && left.chat.entries[0].related.length === 0")
        assert page.evaluate("right.chat.entries[0].related.length === 1 && !!A.tabs.cache(ids[2]).chat")
        # Deliver a load of the old state after the refresh of both panes.
        page.evaluate("""window.fetchBefore = window.fetch;
          window.fetch = async (...args) => {
            const resp = await fetchBefore(...args);
            if (String(args[0]).includes('/chats/'+ids[1]+'?skip=')) {
              window.fetch = fetchBefore;
              await new Promise(resolve=>{window.releaseOld=resolve});
            }
            return resp;
          };
          window.oldLoad=A.loadChat(right); 1""")
        page.wait("typeof releaseOld === 'function'")
        asset_visibility.change(project, ids[0], "e0-0", picture, "source", True)
        page.evaluate("A.refreshRelated(ids[0], 'source')")
        page.evaluate("releaseOld(); oldLoad")
        assert page.evaluate("A.slots().every(s=>s.chat.entries[0].related.length === 0)")
        assert page.evaluate("!A.tabs.cache(ids[2]).chat && A.tabs.cache(ids[2]).draft === 'keep'")
        assert page.evaluate("left.chat.entries[0].id === 'e0-0' && !right.loading")
        # An old project's completion cannot reload the current workspace.
        page.evaluate("window.previous=right.chat; A.refreshRelated(null,'source','elsewhere')")
        assert page.evaluate("right.chat === previous")
        # A second window tells this one about a restore. It must not echo the event.
        asset_visibility.change(project, ids[0], "e0-0", picture, "source", False)
        page.evaluate("""window.peer=new BroadcastChannel('askdb');window.echoes=0;
          peer.onmessage=e=>{if(e.data?.related) echoes++};
          peer.postMessage({project:'p',related:{cid:null,scope:'source'}})""")
        page.wait("right.chat.entries[0].related.length===1")
        assert page.evaluate("echoes===0 && left.chat.entries[0].id==='e0-0' && !left.chat.entries[0].related.length")
        # Transient failure after the exclusion was saved: the normal poll retries even without a tree edit.
        asset_visibility.change(project, ids[1], "e1-0", picture, "output", True)
        page.evaluate("""window.fetch=async (...args)=>{
            if (!String(args[0]).includes('/chats/'+ids[1]+'?skip=')) return fetchBefore(...args);
            window.fetch=fetchBefore;
            return new Response('{"error":"retry"}',{status:500});
          }; A.refreshRelated(ids[1],'output').catch(()=>{})""")
        page.evaluate("A.syncChat(right)")
        assert page.evaluate("!right.chat.entries[0].related.length")


def test_reopen_an_inactive_page_and_ignore_a_reply_after_switching_projects(tmp_path):
    project, other = [Project(tmp_path / "ws" / name) for name in ("p", "q")]
    project.init()
    other.init()
    store = chats.ChatStore(project)
    cid, second = [store.create("chat", None, title)["id"] for title in ("a", "b")]
    picture = {"id": "a" * 10, "kind": "image", "sha": "a" * 64, "sensitive": False}
    for i in range(chats.PAGE_SIZE + 1):
        store.append(cid, {"id": f"e{i}", "question": "확인", "text": "답변", "related": [picture] if not i else []})
    store.append(second, {"id": "another", "question": "확인", "text": "둘"})
    store = chats.ChatStore(other)
    destination = store.create("chat", None, "c")["id"]
    store.append(destination, {"id": "different", "question": "확인", "text": "다른 프로젝트"})
    with opened(project, "ask/" + cid) as page:
        page.wait("document.querySelector('.entry')")
        page.evaluate("import('/static/app.js').then(m=>{window.A=m.app})")
        page.wait("A.state.chat?.older")
        page.evaluate("A.loadChat(A.slots()[0], A.state.chat.older)")
        page.wait("A.state.chat.entries[0].id === 'e0'")
        page.evaluate(f"A.openChat('{second}')")
        page.wait("A.state.chat?.entries[0]?.id==='another'")
        asset_visibility.change(project, cid, "e0", picture, "source", True)
        page.evaluate("A.refreshRelated(null, 'source')")
        page.evaluate(f"A.openChat('{cid}')")
        page.wait("A.state.chat?.entries[0]?.id==='e0' && !A.state.chat.entries[0].related.length")
        assert page.evaluate("!!document.querySelector('.rp-undo') && !document.querySelector('.rp-thumb')")
        page.evaluate("""window.fetchBefore = window.fetch; window.fetch = async (...args) => {
          const resp = await fetchBefore(...args);
          if (String(args[0]).includes('/projects/p/chats/') && String(args[0]).includes('?skip=')) {
            window.fetch = fetchBefore;
            await new Promise(resolve=>{window.releaseOld=resolve});
          }
          return resp;
        }; window.reloadOld=A.refreshRelated(null,'source','p'); 1""")
        page.wait("typeof releaseOld === 'function'")
        page.evaluate(f"A.go('ask','q','{destination}')")
        page.wait("A.state.id==='q' && A.state.chat?.entries[0]?.id==='different'")
        page.evaluate("releaseOld(); reloadOld")
        assert page.evaluate(f"A.state.chat.entries[0].id==='different' && !A.state.tabs.has('{cid}')")
        assert page.evaluate("A.slots().every(s=>s.loading===0)")
