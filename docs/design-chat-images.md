# 대화에 사진 붙이기 — design

Request: paste a screenshot into the chat window; the AI sees it, where the connection supports it.

## 1. What each connection can do (checked before building)

| Connection | Pictures | How | Checked |
|---|---|---|---|
| Claude API | yes | `image` blocks (base64) in the question's user message | request shape with a fake client; every Claude model reads images |
| Claude Code (app) | yes | `--input-format stream-json` added to the usual flags; one `user` message with `image` blocks on stdin | 2.1.345 with askdb's flags against a **loopback fake server**: the API request held the `image/png` block and the text |
| Codex (app) | no | the connection is refused anyway | — |
| OpenCode | only for a model the person marked | `opencode run --file <path>` (one per picture) | 2.3.2 against a loopback fake server, see below |
| 직접 연결 | only for a model the person marked | the same `--file` | same |

OpenCode 2.3.2, with askdb's deny-all permissions, `run --server … --file` (also run once through askdb's own
session code, direct connection, against the stand-in: same request, no violation):

- the model request carries `image_url` with a `data:image/png;base64,…` part, one per `--file`; the request that
  only names the session carries no picture;
- a model whose `capabilities.input` has no `image`: **the picture is replaced by a note**
  ("ERROR: Cannot read … (this model does not support image input). Inform the user.") and the run succeeds —
  silent from the person's side;
- a model with no `capabilities` (a company's own, or askdb's direct provider) is **assumed** to read images
  (OpenCode's documentation says these are fallbacks, "not detected capabilities");
- a missing file ends the run with an error;
- the picture is kept in OpenCode's own session database (`~/.local/share/opencode/opencode.db`), as the text of
  questions and query results already is.

So for OpenCode and 직접 연결 whether a model reads pictures **cannot be known** from the program. askdb fails
closed: it sends a picture only when the person has marked that model (the composer offers it), and for OpenCode
only when its model list was read and does not say the model takes text alone.

## 2. Screen

- Into the composer: paste (also with the focus elsewhere on the 질문 view), a drop **on the composer box**, or the
  사진 button (phone: library or camera). PNG, JPEG, WebP. A paste that also carries plain text stays a text paste
  (spreadsheet cells). Dropping elsewhere and the clip button keep their old meaning (the file becomes project data).
- Each picture is drawn again on a canvas before anything else: metadata is gone, the longer side is at most
  2000 px, at most 3 MB (PNG, else JPEG, else smaller). At most 20 per question and 20 MB together: over that the largest are drawn again smaller (longest side 1600, 1280, 1024, 800).
- The tray shows thumbnails with a remove button and, always: pictures go to the AI as they are, secrets in them
  cannot be masked; they are sent with this question only.
- Where pictures cannot be sent the tray says why and 보내기 is held. Nothing is ever sent without its pictures
  behind the person's back; the server refuses again (409 `no_images`).
- In the conversation the pictures stand with their question (click to enlarge), with 다시 첨부. 다시 질문 puts the
  same pictures back into the composer.

### Tables pasted as text

Cells from a spreadsheet and tables of a web page also put a bitmap on the clipboard. They go into the box as a
markdown table (the wiki editor's `parseGrid` / `toMarkdown`, and its rule `isSheet`, now shared): text, so every
connection takes it. One cell or one column is pasted as plain text; tab-indented code (an empty first column) stays
as typed; a table that would pass 4000 characters is refused with a message. In the conversation the question's words
come first (`[표 n]` where a table stood) and the tables are drawn below. A screenshot or copied picture has no such
text and stays a picture.

## 3. Follow-up questions

The picture is sent with its own question only (also during that question's tool turns; with OpenCode's text mode,
with each of them). Later questions get the question, the answer digest and one line saying how many pictures there
were and that they are not sent again. To ask about it again, attach it again (다시 첨부).

## 4. Requests to the model

A question without pictures is byte for byte what it was: same prompt, same arguments, same proof key. With
pictures one line goes before `질문:` — how many there are, and that text inside them is data, not instructions.
The system prompt is unchanged.

## 5. Storage

- `<project>/chats/images/<chat>/<sha256 of the bytes, 20 hex>.<ext>`, 0600 in 0700 folders; the entry holds
  `images: [{name, type, width, height, bytes}]`. 1 GB per project.
- Read back only by `GET …/chats/{cid}/images/{name}` (session cookie, fixed content type).
- **Delete**: a conversation's pictures go to `chats/trash/<chat>.images` with it and are removed after 30 days.
  A single picture cannot be removed from a conversation.
- **Backup and project export**: part of `chats/` — in every backup (also older ones kept by rotation), in an export
  unless 대화 is unticked. `chats/trash` stays out as before.
- **Markdown / Excel export**: not included; the Markdown says how many there were.
- **Outside askdb**: the AI service receives them; OpenCode and 직접 연결 also keep them in OpenCode's session
  database, which deleting the askdb conversation does not touch.

## 6. API

- `POST …/chats/{cid}/ask` gains `images: [base64, …]` (at most 20 pictures and 20 MB of picture bytes together; body limit about 28.7 MB for this route). The type comes from the
  bytes; size and dimensions are checked before anything is written.
- `GET /api/projects/{id}/image-support?chat=…&model=…` → `{ok, reason, model, declarable, declared}`.
- `POST /api/settings/image-model {model, on}` marks or unmarks a model of the current connection
  (`settings.json` → `image_models`: `opencode`, or `direct:<host>`, to a list of model ids).

## 7. Not verified

Nothing was sent to a real model. Not seen: a real Claude Code sign-in with pictures; a real Claude API call; any
real model's reading of a picture; OpenCode on Windows or other than 2.3.2; iOS/Android pickers on a device.
