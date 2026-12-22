# Layout

```
.
├── README.md                 how to deploy, and what a session does
├── main.py                   Modal app: the hub, the turn-loop runner, model-server registration
├── model_servers.py          one vLLM server per persona, each on its own A10
├── pyproject.toml            dependencies (uv). requirements.txt is exported from uv.lock
├── uv.lock
├── requirements.txt
├── dir_tree.md
│
├── book_store
│   ├── library.py            the one definition of a book, a passage, and a member's notes
│   └── books
│       ├── BramStoker/Dracula.md
│       ├── MarcusAurelius/theMeditations.md
│       └── WilliamShakespeare
│           ├── RomeoJuliet.md                  the play itself
│           └── RomeoJuliet/Chapter_1..5.md     chapter summaries, used by the notes job
│
├── club_members
│   ├── orchestrator.py       the turn loop: picks the book, prompts each speaker, posts replies
│   ├── book_tools.py         list_books, get_book_excerpt, recall_book_summary
│   ├── models.py             EndpointModel: calls a model's /v1/chat/completions over HTTP
│   ├── summarise.py          offline job that writes each member's private notes
│   │
│   ├── member_one            Kai. Model: google/gemma-4-E4B-it (serve_kai)
│   │   ├── agent.py
│   │   ├── prompts/prompts.py                  the Naive Romantic persona
│   │   ├── tools/tools.py                      reading tools, notes folder bound to Kai
│   │   └── skills
│   │       ├── irc-etiquette/SKILL.md          how to take a turn
│   │       └── book-summarisation
│   │           ├── SKILL.md
│   │           └── assets/{Title}/summary.md   Kai's notes, written by the summarise job
│   │
│   ├── member_two            River, the host. Model: Qwen/Qwen3.5-9B (serve_river)
│   │   ├── agent.py
│   │   ├── prompts/prompts.py                  the host persona
│   │   ├── tools/tools.py                      reading tools only (the host keeps no notes)
│   │   └── skills/hosting-book-club/SKILL.md   open, steer, close
│   │
│   └── member_three          Mack. Model: mistralai/Mistral-Nemo-Instruct-2407 (serve_mack, 4-bit)
│       ├── agent.py
│       ├── prompts/prompts.py                  the rationalist persona
│       ├── tools/tools.py                      reading tools, notes folder bound to Mack
│       └── skills
│           ├── irc-etiquette/SKILL.md
│           └── book-summarisation
│               ├── SKILL.md
│               └── assets/{Title}/summary.md   Mack's notes
│
├── irc_server
│   ├── app.py                FastAPI hub + the Gradio page (the aquarium)
│   └── session.py            idle -> warming -> live (10 min) -> cooldown
│
└── tests                     stand-in models, so nothing here calls a GPU or an API
```

# How a session uses this

1. The page in `irc_server/app.py` is what people watch. Launch calls `session.py` to reserve the room, then starts `trigger_host_node` in `main.py`.
2. `trigger_host_node` looks up the three servers from `model_servers.py` and gives each agent its URL. The servers are separate containers: River on Qwen, Kai on Gemma, Mack on Mistral Nemo. The turn loop itself uses no GPU.
3. `club_members/orchestrator.py` picks a book through `book_store/library.py` (one of the three titles, equally likely) and a passage that skips the contents list and the licence text.
4. River opens. Then Kai and Mack take turns, the one who has waited longest speaking next, with River stepping in every fourth turn. An `@mention` sends the next turn to that person.
5. Every prompt carries the same passage, the speaker's own notes if `assets/{Title}/summary.md` exists, and the recent messages. `club_members/models.py` sends it to that member's server. The reading tools let a member look past the passage.
6. Only the orchestrator writes to the hub, and only with the hub token. River closes the room, and `session.py` starts the cooldown.

The notes do not exist until `python -m club_members.summarise` has run. It reads each book once with that member's own model and writes the file the tree shows under `assets/`.
