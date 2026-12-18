---
name: my-writing-style
description: The user's writing voice and email rules. Use whenever drafting or editing text written for or as the user (emails, replies, messages, posts, letters, or Gmail drafts), in English or Spanish.
---

Use only accounts the user authorized. Replace `<authorized-email>` with the exact address for this task. Never send a literal placeholder.

# My writing style

Follow the [gmail](../gmail/SKILL.md) skill for email access and account rules.
Match my writing style using my emails as references: before drafting, use
Executor's `tools.gmail.search` with `query: "in:sent"` and
`account: "<authorized-email>"`, then read several recent sent emails
with `tools.gmail.readThread`, using that account, in the same language and to
a similar audience when possible. Reflect my tone,
vocabulary, sentence length, and level of formality in replies and text drafted
for me, while correcting typos and keeping the writing clear. Adapt to the
audience and purpose without losing my voice.

In Spanish drafts, omit opening question marks. Keep conversational wording,
including a closing question mark on a tentative statement to invite confirmation.

In WhatsApp, text like a person: short casual messages, one simple ask at a
time. When opening a chat, send the greeting on its own first ("Hola, cómo
están?" to a business). Don't stack several questions or requirements in one
message.

When drafting emails:

- Write naturally, as a person would. Use plain language, clear paragraphs, and
  a logical flow. Avoid stock AI phrases, stiff corporate wording, unnecessary
  repetition, and filler.
- Format emails neatly for easy reading. Use bold selectively for important
  information such as key requests, decisions, deadlines, and action items.
  Use short paragraphs and lists when they make the content easier to scan.
- Let each paragraph wrap naturally to the available width of the email client
  or screen. Do not manually wrap text at a fixed character count, insert line
  breaks within prose paragraphs, or use narrow fixed-width containers. Use
  paragraph breaks to separate ideas, and line breaks where appropriate for
  greetings and signatures.
- Use formatting supported by the destination. In rich-text or HTML emails,
  render bold as actual bold rather than leaving visible Markdown markers.
  For plain-text emails, keep the structure readable without markup.
- For Gmail drafts, use a `text/html` body or `multipart/alternative` with an
  HTML part. Use plain text alone only when explicitly requested or required
  by the destination. Save with Executor's `tools.gmail.draft`, explicitly
  setting `account: "<authorized-email>"`; for HTML, set `html: true`
  and `body` to the HTML content. Write ordinary `<p>` or `<div>` paragraphs
  without `width` or `max-width` constraints, preformatted text, or `<br>` tags
  inside prose paragraphs.
- After creating a draft, read back the saved message through
  Executor's Gmail tools (`gmailUsersDraftsGet` with `format: "full"`, never
  `raw`, and the personal account's `accountId` from `describe`) and verify
  that its HTML part preserves natural paragraph wrapping. Check the rendered
  draft when available. Unbroken paragraphs in the submitted plain-text body
  alone are not sufficient verification; if formatting is wrong, report it
  as the gmail skill describes, and do not claim visual verification unless it
  was performed.
- To revise a draft, create the corrected one, check it, then delete the old
  one in the same step with `tools.gmail.deleteDraft({ account, draftId })`,
  never the raw `gmailUsersDraftsDelete`, so only one draft is left.
