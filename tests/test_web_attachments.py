"""Browser file drops, restored file references and failed reads, with a local model fake."""
from __future__ import annotations

import json

import pytest

from browser_ui import click, key, review_screenshots
from fakes import FakeResponses, say
import test_web_e2e_more as e2e

page = e2e.page
PREFIX = "/example/documents/"
NAME = "考勤统计-1.xls"


@pytest.fixture()
def attachments(tmp_path, isolated_home, page):
    model = FakeResponses([[say("Read the file reference.")]])
    # Keep the session and snapshot store outside the project being rewound.
    project = tmp_path / "project"
    project.mkdir()
    httpd, _ = e2e.serve(project, model.url, page)
    try:
        yield page, model
        assert not page.exceptions
    finally:
        e2e.stop(httpd, model)


def drop(page, name=NAME, shift=False):
    return page.eval("""(() => {
      const transfer = new DataTransfer();
      transfer.items.add(new File(['spreadsheet bytes'], NAME, {type: 'application/vnd.ms-excel'}));
      transfer.setData('text/plain', PREFIX + NAME);
      const event = new DragEvent('drop', {dataTransfer: transfer, bubbles: true, cancelable: true, shiftKey: SHIFT});
      input.dispatchEvent(event);
      return event.defaultPrevented;
    })()""".replace("NAME", json.dumps(name)).replace("PREFIX", json.dumps(PREFIX))
                     .replace("SHIFT", json.dumps(shift)))


def restore_reference(page, name=NAME):
    path = json.dumps(PREFIX + name, ensure_ascii=False)
    page.eval(f"restoreUserMessage({json.dumps(path)})")


@pytest.mark.parametrize("shift", [False, True])
def test_binary_drop_never_inserts_a_path_or_sends_the_file(attachments, shift):
    page, model = attachments
    page.eval("setInput('Keep my draft'); grow()")
    assert drop(page, shift=shift)
    assert page.eval("input.value") == "Keep my draft"
    assert page.eval("view.files.length") == 0
    assert "Requires a local file path" in page.eval("$('thumbs').textContent")
    assert "mention it with @" in page.eval("$('toasts').textContent")
    page.eval("send()")
    assert page.eval("view.session") is None
    assert not model.requests


def test_restored_card_sends_the_original_reference(attachments):
    page, model = attachments
    page.eval("setInput('帮我分析考勤'); grow()")
    restore_reference(page)
    assert page.eval("input.value") == "帮我分析考勤"
    assert page.eval("$('thumbs').textContent").startswith(NAME)
    assert PREFIX not in page.eval("$('thumbs').textContent")
    assert page.eval("document.querySelector('.file-card').title") == PREFIX + NAME
    assert page.eval("Boolean(document.querySelector('.file-card .type-spreadsheet'))")
    assert page.eval("view.files.length") == 1
    page.eval("attach([new File(['Notes'], 'notes.txt', {type:'text/plain'})])")
    page.wait_for("view.files.length === 2")
    page.eval("send()")
    page.wait_for("document.body.textContent.includes('Read the file reference.')")
    sent = model.requests[0]["input"][0]["content"][0]["text"]
    assert sent.endswith(f"帮我分析考勤\n\n{PREFIX}{NAME}\n\nnotes.txt:\n```txt\nNotes\n```")
    assert "spreadsheet bytes" not in sent and "data:image" not in sent
    assert page.eval("input.value === '' && view.files.length === 0 && $('thumbs').hidden")


def test_document_only_send_does_not_run_a_slash_command(attachments):
    page, model = attachments
    restore_reference(page, '月度考勤 "final" 1.xlsx')
    assert page.eval("input.value") == ""
    page.eval("send()")
    page.wait_for("document.body.textContent.includes('Read the file reference.')")
    sent = model.requests[0]["input"][0]["content"][0]["text"]
    assert sent.endswith(json.dumps(PREFIX + '月度考勤 "final" 1.xlsx', ensure_ascii=False))


def test_failed_send_restores_the_card_and_draft(attachments):
    page, _ = attachments
    restore_reference(page)
    page.eval("setInput('Keep my question'); grow(); window.originalApi = api; "
              "api = (path, body) => path.endsWith('/message') ? Promise.reject(Error('Offline test')) "
              ": originalApi(path, body); send()")
    page.wait_for("!view.sending && Boolean(document.querySelector('.file-card'))")
    assert page.eval("input.value") == "Keep my question"
    assert page.eval("view.files[0].path") == PREFIX + NAME
    assert 'Offline test' in page.eval("$('notice').textContent")


def test_cards_and_brand_copy_survive_reload_and_fit_small_windows(attachments):
    page, _ = attachments
    restore_reference(page)
    restore_reference(page, "A very long document filename — 中文资料.pdf")
    page.eval("keepDraft(); saveDrafts(); window.firmhandStorage?.flush()")
    page.call("Page.reload")
    page.wait_for("typeof view !== 'undefined' && view.files.length === 2")
    assert page.eval("input.value") == ""
    page.wait_for("Boolean(document.querySelector('.welcome-tagline img')?.naturalWidth)")
    assert page.eval("document.querySelector('.welcome-title img').alt") == "Give the model a firmhand!"
    for language in ("en", "zh"):
        page.eval(f"firmhandLanguage({json.dumps(language)})")
        if language == "zh":
            assert page.eval("document.querySelector('.welcome-title img').alt") == "Give the model a firmhand!"
            assert "本地文件" in page.eval("document.querySelector('.file-card-meta').textContent")
        for width, height in [(1440, 900), (390, 844), (320, 620)]:
            page.set_viewport(width, height)
            assert page.eval("document.documentElement.scrollWidth <= innerWidth")
            assert page.eval("$('composer').getBoundingClientRect().bottom <= innerHeight")
            assert page.eval("[...document.querySelectorAll('.file-card')].every(c => "
                             "c.getBoundingClientRect().right <= $('thumbs').getBoundingClientRect().right + 1)")
            review_screenshots(page, f"document-cards-{language}-{width}")
    click(page, '.file-card-remove')
    assert page.eval("view.files.length") == 1
    click(page, '.file-card-remove')
    assert page.eval("$('thumbs').hidden && document.activeElement === input")


def test_queued_file_reference_can_be_taken_back_as_a_card(attachments):
    page, model = attachments
    restore_reference(page)
    page.eval("window.originalApi = api; window.unqueuedText = null; "
              "api = async (path, body) => { "
              "if (path.endsWith('/message')) { show({type:'queue_changed',state:{...view.state,"
              "queued_messages:[{id:'file-queue',text:body.text,mode:body.mode,images:[]}]}}); "
              "return {result:'queued'}; } "
              "if (path.endsWith('/unqueue')) { unqueuedText = body.text; "
              "show({type:'unqueued',text:body.text}); return {}; } "
              "return originalApi(path, body); }; send()")
    page.wait_for("Boolean(document.querySelector('.note.queued'))")
    assert NAME in page.eval("document.querySelector('.note.queued').textContent")
    assert page.eval("document.querySelector('.note.queued').dataset.text") == PREFIX + NAME
    page.eval("setInput('New thought'); grow()")
    click(page, '.note.queued > .link')
    page.wait_for("view.files.length === 1")
    assert page.eval("unqueuedText") == PREFIX + NAME
    assert page.eval("input.value") == 'New thought'
    assert page.eval("!document.querySelector('.note.queued') && Boolean(document.querySelector('.file-card'))")
    assert not model.requests


@pytest.mark.parametrize(("extension", "mime"), [
    ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
])
def test_office_documents_are_not_mistaken_for_text(attachments, extension, mime):
    page, model = attachments
    name = f"带批注的文案.{extension}"
    page.eval("setInput('按批注修改'); grow(); "
              f"attach([new File([new Uint8Array([80,75,3,4,0])], {json.dumps(name)}, "
              f"{{type:{json.dumps(mime)}}})])")
    assert page.eval("view.files.length") == 0
    assert page.eval("attachmentReads[0].error") == "Requires a local file path"
    assert not model.requests


def test_text_mime_types_still_attach_contents_without_a_text_extension(attachments):
    page, _ = attachments
    types = ["text/plain", "application/json", "application/ld+json", "application/xml",
             "application/xhtml+xml", "application/yaml", "application/x-yaml", "application/toml",
             "application/javascript", "application/typescript", "application/x-sh", "application/sql"]
    page.eval(f"attach({json.dumps(types)}.map((type, i) => new File(['contents'], 'file-' + i, {{type}})))")
    page.wait_for(f"view.files.length === {len(types)} && !pendingAttachments().length")
    assert page.eval("view.files.every(f => f.text === 'contents' && !f.path)")


@pytest.mark.parametrize("failure", ["binary", "unreadable", "large"])
def test_failed_attachment_blocks_click_enter_and_queue_without_losing_draft(attachments, failure):
    page, model = attachments
    bad = {
        "binary": "new File([new Uint8Array([0])], 'bad.txt', {type:'text/plain'})",
        "unreadable": "{name:'bad.txt',type:'text/plain',size:1,text:async () => {throw Error('Unreadable')}}",
        "large": "new File(['x'.repeat(200001)], 'bad.txt', {type:'text/plain'})",
    }[failure]
    page.eval("setInput('Keep my question'); grow(); "
              f"attach([new File(['Notes'], 'notes.txt', {{type:'text/plain'}}), {bad}])")
    page.wait_for("Boolean(document.querySelector('#thumbs .bad')) && view.files.length === 1")
    click(page, '#send')
    page.wait_for("$('notice').textContent.includes('Remove or reattach')")
    key(page, 'Enter')
    page.eval("send('queue')")
    assert page.eval("view.session") is None
    assert page.eval("input.value") == "Keep my question"
    assert page.eval("view.files[0].text") == "Notes"
    assert page.eval("Boolean(document.querySelector('#thumbs .bad'))")
    assert not model.requests
    page.eval("firmhandLanguage('zh')")
    page.wait_for("$('notice').textContent.includes('移除或重新添加')")
    page.eval("firmhandLanguage('en')")
    click(page, '#thumbs .bad button')
    click(page, '#send')
    page.wait_for("document.body.textContent.includes('Read the file reference.')")
    sent = model.requests[0]["input"][0]["content"][0]["text"]
    assert sent.endswith("Keep my question\n\nnotes.txt:\n```txt\nNotes\n```")
    assert 'bad.txt' not in sent


def test_browser_office_document_stays_visible_as_failed_and_blocks_send(attachments):
    page, model = attachments
    page.eval("setInput('Read the document'); grow(); "
              "attach([new File([new Uint8Array([80,75,3,4,0])], 'paper.docx', "
              "{type:'application/vnd.openxmlformats-officedocument.wordprocessingml.document'})])")
    page.wait_for("Boolean(document.querySelector('#thumbs .bad'))")
    assert 'Requires a local file path' in page.eval("$('thumbs').textContent")
    page.eval("send()")
    assert page.eval("view.session") is None
    assert page.eval("input.value") == 'Read the document'
    assert not model.requests
    # An error in another conversation must not block this draft.
    page.eval("keepDraft(); view.session = 'other'; bringDraft(); "
              "attach([new File([new Uint8Array([0])], 'bad.txt', {type:'text/plain'})])")
    page.wait_for("Boolean(document.querySelector('#thumbs .bad'))")
    page.eval("keepDraft(); view.session = null; bringDraft()")
    click(page, '#thumbs .bad button')
    page.eval("send()")
    page.wait_for("document.body.textContent.includes('Read the file reference.')")
    assert model.requests[0]["input"][0]["content"][0]["text"].endswith('Read the document')
