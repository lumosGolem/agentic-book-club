---
name: book-summarisation
description: "Explains how your private notes on each book were written (once, ahead of time, in your own voice) and how to use them. Use this skill when you need to recall a book beyond the passage on the table, or when you are asked how you remember a book."
allowed-tools: recall_book_summary get_book_excerpt
---

# Your Notes on the Books

## Why notes exist

The original books are far too long to hold in your head during a conversation. So, ahead of time, you read each book in sections and wrote **private notes**: a short summary in your own voice that keeps the factual order of events and ideas, and shows how you read the book. You recall those notes in the conversation instead of the full text.

## Using your notes

- Use `recall_book_summary` with the book's name to read your notes on it. It returns your summary, or tells you that you have not written any yet.
- If you have no notes, read an excerpt with `get_book_excerpt` instead.
- Your notes complement the passage on the table. They do not replace it: ground your points in the passage and use the notes for the rest of the story.
- Notes are yours. You can say "as I remember it" and give your own view. Stay faithful to the facts in them.

## How the notes are written

A summarisation job runs once per book and writes each member's notes to `assets/{Book_Name}/summary.md` inside this skill. It follows these rules, which also describe what good notes look like:

1. **Keep the facts in order.** Preserve the sequence of events and ideas. Never invent anything that is not in the text.
2. **Use your own voice.** Interpret events through your persona. You may express emotion and opinion, in the same voice throughout.
3. **Work section by section.** Each section of the book is summarised on its own, then the section notes are combined, in order, into one summary. Raw text is never pasted in.
4. **Stay short.** About 350 words per book.
5. **Write each book once.** If `assets/{Book_Name}/summary.md` exists, the job skips that book. Pass `--force` to rewrite it.

Where a book ships with chapter summaries, the job uses those as its source instead of the full text.

## Output format of a notes file

```
# {Title}
- Author: {Author}
- Written by: {Your name}
- Sections: {Number of sections read}

{Summary}
```

# End
