"""The editor's rendered caret and source selection name the same text, in both directions."""
import pytest

from askdb.config import Project
from doc_workspace import opened

pytestmark = pytest.mark.browser


def test_visual_text_and_boundaries(tmp_path):
    project = Project(tmp_path / "ws/p")
    project.init()
    with opened(project, "wiki") as page:
        page.wait("location.pathname === '/' && document.readyState === 'complete'")
        page.evaluate("""(async () => {
          const {project} = await import('/static/wikirichtext.js');
          const host = document.createElement('div');
          host.contentEditable = 'true';
          document.body.append(host);
          window.renderBlock = (s, opts) => {
            const m = project(s, opts);
            if (!m) return null;
            host.replaceChildren(m.node);
            window.m = m;
            for (let i = 0; i <= m.text.length; i++) for (const dir of ['left', 'right']) {
              const raw = m.fromText(i, dir);
              const at = m.point(raw);
              if (m.toSource(at.node, at.offset) !== raw || m.toText(at.node, at.offset) !== i) {
                throw Error(JSON.stringify([s, i, dir, raw, m.toSource(at.node, at.offset), m.toText(at.node, at.offset)]));
              }
            }
            return m.text;
          };
        })()""")
        assert page.evaluate("renderBlock('## 한글 **굵게** *기울임* ~~취소~~ ==형광== `코드`')") == "한글 굵게 기울임 취소 형광 코드"
        assert page.evaluate("m.node.querySelector('h2 strong').textContent") == "굵게"
        assert page.evaluate("m.node.querySelector('del').textContent") == "취소"
        assert page.evaluate("m.node.querySelector('em').textContent") == "기울임"
        assert page.evaluate("m.node.querySelector('code').textContent") == "코드"
        assert page.evaluate("m.node.querySelector('mark').textContent") == "형광"
        assert page.evaluate("[m.fromText(3, 'left'),m.fromText(3),m.fromText(5, 'left'),m.fromText(5)]") == [6, 8, 10, 12]
        assert page.evaluate("m.select(8, 10); String(getSelection())") == "굵게"
        assert page.evaluate("renderBlock('일반 :color[**한글** *표시*](purple) 🌊')") == "일반 한글 표시 🌊"
        assert page.evaluate("m.node.querySelector('.md-color-purple strong').textContent") == "한글"
        assert page.evaluate("m.node.querySelector('.md-color-purple em').textContent") == "표시"
        assert page.evaluate("m.marks.at(-1)") == {
            "mark": "color", "color": "purple", "from": 3, "start": 10, "end": 21, "to": 30,
        }
        assert page.evaluate("renderBlock(':color[둘](orange)', {cell:true})") == "둘"
        assert page.evaluate("m.select(m.fromText(0),m.fromText(1,'left')); String(getSelection())") == "둘"
        assert page.evaluate("renderBlock(':color[셋](unknown)')") == ":color[셋](unknown)"
        assert page.evaluate("m.node.querySelector('.md-color') === null")
        assert page.evaluate("renderBlock('**문단 *강조* 단어**\\n둘 🌊')") == "문단 강조 단어\n둘 🌊"
        assert page.evaluate("m.node.querySelector('strong em').textContent") == "강조"
        assert page.evaluate("renderBlock('[[문서#소제목|읽기]] [그림](https://example.invalid/a(b))')") == "읽기 그림"
        assert page.evaluate("m.node.querySelectorAll('a, img, script').length") == 0
        assert page.evaluate("renderBlock('\\\\*문자\\\\* · {{k:용어}}')") == "*문자* · 용어"
        assert page.evaluate("renderBlock('A\\\\|B **둘**', {cell:true})") == "A|B 둘"
        assert page.evaluate("renderBlock('> 첫째\\n> **둘째**')") == "첫째\n둘째"
        assert page.evaluate("renderBlock('3. [x] 하나\\n4. 둘')") == "하나\n둘"
        assert page.evaluate("m.node.querySelector('ol').start") == 3
        assert page.evaluate("m.node.querySelector('li input').checked")
        assert page.evaluate("renderBlock('****', {caret:2})") == ""
        assert page.evaluate("m.marks") == [{"from": 0, "start": 2, "end": 2, "to": 4, "mark": "**"}]
        assert page.evaluate("m.fromText(0)") == 2
        assert page.evaluate("renderBlock('  공백  \\n  유지 ')") == "  공백  \n  유지 "
        assert page.evaluate("renderBlock('### ')") == ""
        assert page.evaluate("renderBlock('![그림](a.png)')") is None
        assert page.evaluate("renderBlock('---')") is None
        assert page.evaluate("renderBlock('~~~sql\\nselect 1\\n~~~')") is None
        assert page.evaluate("renderBlock('<img src=x onerror=alert(1)>')") == "<img src=x onerror=alert(1)>"
        assert page.evaluate("m.node.querySelector('img')") is None
        assert page.evaluate("renderBlock('**굵게**', {caret:1})") == "굵게"
        assert page.evaluate("renderBlock('### **제목**', {caret:5})") == "제목"
        assert page.evaluate("renderBlock('한 줄\\n\\n다음 줄\\n')") == "한 줄\n\n다음 줄\n"
        assert page.evaluate("renderBlock('> 첫 줄\\n>\\n> 다음 줄')") == "첫 줄\n\n다음 줄"
        assert page.evaluate("renderBlock('- 첫째\\n  - 하위\\n- 둘째')") == "첫째\n하위\n둘째"
        assert page.evaluate("renderBlock('### 제목', {cell:true})") == "### 제목"
        for prefix in ("", "# ", "### ", "- ", "- [ ] ", "1. ", "> "):
            assert page.evaluate(f"renderBlock('{prefix}')") == ""
            expected = len(prefix)
            assert page.evaluate("m.fromText(0)") == expected
            assert page.evaluate("m.fromText(0, 'left')") == expected
            assert page.evaluate("m.select(m.fromText(0)); m.toSource(getSelection().anchorNode, "
                                 "getSelection().anchorOffset)") == expected
            assert page.evaluate(f"renderBlock('{prefix}한글')") == "한글"
            assert page.evaluate("[m.fromText(0), m.fromText(2)]") == [expected, expected + 2]
        for source, visible in (("- 첫째\\n- ", "첫째\n"), ("> 첫째\\n> ", "첫째\n"),
                                ("1. 테스트\\n2. ", "테스트\n"), ("# 첫 제목\\n\\n", "첫 제목\n\n")):
            assert page.evaluate(f"renderBlock('{source}')") == visible
            size = len(source.replace("\\n", "\n"))
            assert page.evaluate("m.fromText(m.text.length)") == size
            assert page.evaluate("m.fromText(m.text.length, 'left')") == size
        assert page.evaluate("renderBlock('- 하나\\n  - 둘\\n- 셋')") == "하나\n둘\n셋"
        assert page.evaluate("m.node.querySelectorAll('li').length") == 3
        assert page.evaluate("renderBlock('1. 하나\\n\\n2. 둘')") == "하나\n\n둘"
        assert page.evaluate("m.node.querySelectorAll('li').length") == 2
