# sazed-agent

The mind of **sazed**, a personal knowledge base you feed and query from a Telegram chat.

It lives on your own computer and keeps a thread open towards
[`sazed-bot`](https://github.com/flongo82/sazed-bot), the always-open door on Cloudflare.
Through it comes every message: the agent reads it all the way through (it transcribes
videos and voice messages, extracts the text of pages and documents, looks inside photos),
understands whether it is something to keep, a question, or both, and answers in the same
chat.

What deserves to be remembered goes into **coppermind**, the catalogue, so that it can be found
again.

In Brandon Sanderson's *Mistborn*, Sazed is a Terrisman Keeper who stores knowledge in
copperminds and draws it out again whenever someone needs it: hence the names. This repository
is the Keeper's mind; coppermind, what it keeps.

## What it does

**Keeps what you send.** Every message gets 👍 as soon as it arrives, and nothing else is said
about what you keep. Each link becomes an item, with its platform and site; short links
(share.google, bit.ly…) are followed to their true address first. Photos, videos, voice
messages and documents stay in the Telegram chat, and coppermind points back to their message.
The same link or file sent twice stays one item; an edited message updates its items. Only
the latest version of a message writes and answers: an attempt left over from an older version
writes nothing, and an edited question is answered once, as it reads now (not again, if an
earlier version already had its answer).

**Understands your words in the conversation.** Claude reads each message with the recent
conversation and tells what the words are for: a note, a comment on something you sent (in
the same message, just before, or in a message you replied to), a question or a request. Words
spoken in a voice message count like typed ones, so a question asked aloud gets its answer.

**Keeps together what you send together.** Photos, videos or documents picked together reach
the bot as separate messages (an album), and Telegram puts the caption, or a reply, on one of
them only. sazed takes what you say of one as said of them all: the comment, and the place and
day your words tell. So the words you wrote find every photo of the album, whichever one they
were attached to and whenever the others arrived.

**Reads the sources**, one at a time, in a lane of its own:

- web pages: title, description, structured data (recipes with ingredients and steps) and
  main text;
- Instagram, TikTok and YouTube: their public previews with the cover image, which Claude
  looks at; for YouTube, also the description and the subtitles in the original language
  through yt-dlp, or the audio when there are none; for an Instagram reel whose caption and
  cover say too little, also its video, asked for without an account when Instagram gives it,
  transcribed and read through its frames;
- files sent in the chat: photos are looked at by Claude; voice messages, audio and videos are
  transcribed on your computer by whisper.cpp, and the writing on a video is read on your
  computer too: tesseract reads a frame every second, repeated captions become one, and Claude
  gets that text with a frame for each different caption, to read it cleanly. In a reel without
  sound or caption the writing is often all it says;
- documents (PDF, EPUB, DOCX, ODT, PPTX and ODP presentations, plain text): only their file
  data and first pages unless you ask for more, enough for the title, the authors and a paper's
  abstract. When the first two pages of a PDF say little (a book's cover and title page, the
  first slides) sazed looks a few pages further, within the same amount of text. Of a
  presentation it reads the words of the slides, in the order they are shown. When a published
  work's first pages do not say what it is about, its card is looked up in free catalogues
  (Open Library, Crossref, Wikipedia); personal documents are never looked up. Ask to read a
  document in full, with it or later, and the whole text is read and summarised.

From what was read, Claude gives each item a kind, a title, its authors, topics and a short
summary (Claude Sonnet, which writes better cards and knows more; Haiku understands messages and
answers), and the words written in its images (a photo, a screenshot, the captions of a video),
which coppermind indexes with the text. A name misheard in a transcript is written right when
Claude recognises it. The works a note names (a book to read, a film to see), typed or spoken, are
looked up in the free catalogues too, and the card is written again with what they say: the
title and authors as they are spelled, the year, what the work is about. A source that cannot be
read gets 🤷 on its message. When
sazed cannot tell what something is about, and you wrote nothing with it, it says so and asks you
for a few words: they are kept with it. A message set aside after its attempts, or a source that
could not be read because of a passing problem, comes with a Retry button that starts it over.
`/bilancio` (`/balance`) counts the messages you sent, those processed, those to retry, the
sources that are gone and, apart, those that still exist but cannot be read (access denied, or a
format sazed does not know); a source you described in your own words is kept, and counts in
none of these. With something to retry, it offers Retry all, and Show them,
which replies to each with its own Retry button, ten at a time from the most recent: tap the
quote and the chat jumps to the message.

**Lets go of sources that are gone.** When some links point to sources that no longer exist
(the site itself says so) and you never added words of your own to them, `/balance` offers
"Remove the gone ones". sazed says how many they are and asks for confirmation; after your Yes
it checks each one a last time and removes from coppermind those that still do not answer, then
tells you how it went: how many left, how many answer again and stay, how many could not be
checked and stay. What exists but cannot be read (a site that refuses programs), files, and
anything you described in your own words are never removed. The messages stay in the chat.

**Forgets a message sent by mistake.** Reply to it with `/dimentica` (`/forget`) and sazed asks
for confirmation; after your Yes the message is gone from coppermind (the items only it brought,
its words, what it said about places and days) and from the conversation it remembers, and it
disappears from the chat with sazed's replies to it, the command and the question: as if it
never arrived. Its content does not stay on disk: the local journal keeps only the numbers,
date and sender that recognise a redelivery or a later edit (which arrives already forgotten),
and so do the copies Telegram puts in every message that quotes it (the command itself, the
button taps, your replies to it, and any that arrive later); the text index is compacted, the
WAL emptied and freed pages zeroed (`secure_delete`), and Nominatim's answers about places nobody
mentions any more are dropped, even when they arrive after the Yes. Work still in flight stops:
the rest of a long answer and the files it sends back do not leave, and whatever was already on
its way is removed from the chat as soon as it arrives. Backup copies made before forget it too,
at the next daily copy (or at once with `scripts/backup.py`). Not touched: earlier versions of a
copy that a sync client may keep for a while, sazed's answers to other messages that may mention
it, and a place looked up to answer a forgotten question. Telegram lets bots delete messages for 48
hours only: an older message is forgotten all the same, and sazed tells you to delete it
yourself.

**Knows where and when photos were taken.** Send a photo as a file and its data (EXIF, from
JPEG or an iPhone's HEIC) give the place and the moment it was taken; sent as a photo, Telegram
removes them, so just say where it was, with the photo or later in reply to it ("taken in Syracuse
on 12 August"). Your words count more than the photo's data, and each message keeps what it
said: edit the words away and the place goes back to what an earlier message said, or to the
photo's own data, or to nothing. Places are looked up in
OpenStreetMap's Nominatim, at most once a second and never twice, so they get their town, region
and country: "photos in Sicily", "near Catania" or "where was I on 12 August?" find them.

**Takes in what you kept elsewhere.** If you used a WhatsApp chat as a place to save links,
export it (chat menu → More → Export chat) and run `scripts/import-whatsapp.sh` on the zip or
the text file: every link becomes an item dated when you sent it on WhatsApp, the words sent with
it become its note, and a message of words alone becomes a note. Nothing appears in the Telegram
chat: no reactions, no notices, no request for two words, also for links that are gone by now,
which stay in the catalogue as sources no longer available. The agent reads what was brought
in after whatever arrives from the chat, one item every twenty seconds, with sites spread along
the queue so that none is asked many times in a row. `/balance` counts them; "Retry all" takes
them too, while "Show them" has no message to point at: with no message to carry a sign, sazed
says that it is retrying them and, once they are read, how it went. The attached files stay out
unless you ask: the archive of files is the Telegram chat. With `--files` the bot itself puts
them there, as documents and without a notification sound, each under the date it had and the
words sent with it, and keeps them from that message; a document that WhatsApp exported without
its extension gets it back. A file the chat already holds is skipped, and one beyond the 50 MB a
bot can upload is named, to be sent by hand. Running the import again adds nothing (a longer
export of the same chat adds only what is new; links removed since as gone come back, to be read
again), `--dry-run` only counts, and `--remove` takes
back what an import brought. Android and iPhone exports are read, with day-first or month-first
dates; the times are those of the phone, taken in this computer's time zone.

**Answers questions** in the chat, looking into coppermind with read-only tools: exact
filters and words, meaning (so "desserts that need no oven" finds a tiramisù, even saved with
other words or in another language), one item with its text, the passages of a long text. Ask for a file you
kept ("send me the rent contract") and, after the answer, the bot copies its original message
back into the chat.

## Status

Working end to end with `sazed-bot`, and it can run as a service of your user, with a daily copy
of the catalogue, and the place and date of photos.

## Getting started

You need `sazed-bot` already set up (its `secrets/` folder holds the agent token and the
Worker's address), rootless Podman, and your bot token.

```bash
scripts/setup.sh          # copies the agent token and the Worker's address from ../sazed-bot,
                          # asks for the bot token, writes config.toml
scripts/setup-claude.sh   # asks for a Claude API key from the Claude Console, checks it with
                          # the API and saves it; the model is chosen in config.toml
scripts/setup-whisper.sh  # downloads the whisper.cpp model into models/ (about 574 MB) and
                          # checks it against its known SHA-256
scripts/setup-embeddings.sh  # downloads the embedding model into models/ (about 639 MB) and
                          # checks it against its known SHA-256
scripts/setup-instagram.sh <cookies.txt>  # keeps the instagram.com cookies of a secondary
                          # account, exported from a browser, in secrets/
scripts/setup-mtproto.sh  # asks for the api_id and api_hash of an application created on
                          # my.telegram.org, to download files beyond the Bot API's 20 MB
scripts/build.sh          # builds the sazed-agent image (podman rmi sazed-agent removes it)
scripts/test.sh           # runs the tests in the container, without network access
scripts/run.sh check      # verifies configuration and secrets, without connecting to anything
scripts/run.sh            # starts the agent by hand (podman stop sazed-agent stops it)
scripts/install-backup.sh   # a copy of coppermind every day, into [backup] directory of
                          # config.toml (a folder a cloud client syncs, for example)
scripts/import-whatsapp.sh <export.zip>  # brings the links of an exported WhatsApp chat into
                          # coppermind with their dates (stops the service, imports, starts it
                          # again); --dry-run counts, --remove takes them back
                          # --files also sends the attached files to the Telegram chat
scripts/install-service.sh  # runs it as a service of your user instead (Podman Quadlet and
                          # systemd): it starts at login, restarts if it fails; --remove removes it
scripts/contract-test.sh  # the agent against the Worker's code in wrangler dev, with Node and
                          # wrangler from ../sazed-bot (read-only) and no network access
```

Each of Claude, Whisper, the embedding model and MTProto is optional: without Claude the
words go with the items or become notes, and nothing is described or answered; without the
Whisper model, voice messages and videos are kept and wait to be heard; without the embedding
model, search goes by words only; without MTProto, files beyond 20 MB get 🤷.

Without an account, Instagram gives a reel's video only sometimes; when it does not, the
caption and cover remain, and sazed may suggest downloading the reel from the app (Share →
Download) and sending it as a video. The cookies of a secondary account are optional: Instagram
may limit or suspend an account it sees used by a program, so never use your own. To use one,
log in with it in a browser, export the instagram.com cookies in Netscape format (an extension
such as "Get cookies.txt LOCALLY" does it), run `scripts/setup-instagram.sh` on that file, then
delete the file and do not log out of that session.

An API key is not tied to a model: the agent names the model on every request, from the
`[claude]` section of `config.toml`: `model` (Claude Haiku by default, quick, for understanding
messages and answering) and `careful_model` (Claude Sonnet by default, for the cards of what you
keep, which stay; about a cent each). When one gives an answer that cannot be used, the agent
asks the other. The key comes from the Claude
Console, which bills separately from a claude.ai subscription. Create a key used only by this
agent, so that you can revoke it on its own.

Through MTProto the agent logs in with the bot token, never with your account: `api_id` and
`api_hash` only identify the application. Its session is the one secret the agent writes, in
`secrets/mtproto/`, the only part of `secrets/` mounted writable.

As a service, the agent's logs are in `journalctl --user -u sazed-agent -f`; after
`scripts/build.sh`, `systemctl --user restart sazed-agent` brings in the new image (the build
removes the agent's older images). Right after the computer starts it waits ten seconds before
starting, so as not to collide with the desktop setting itself up. It starts when you log in; to start it with the computer, before any login, enable lingering for your user
(`loginctl enable-linger`).

Run one agent per bot. If another agent connects to the same Worker, the Worker closes this
one's connection (code 4000) and this one stops with exit code 2 instead of fighting back: two
agents would split your messages between two journals. To move the agent to another computer,
stop it here first, then copy this folder with its `data/` and `secrets/`.

## How it works

| Part | How |
|---|---|
| Connection | WebSocket client towards `sazed-bot`: backlog on start, periodic `ping`, `ack` once a message is safely in the local journal; reconnects by itself after a dropped connection or a sleep. An agent that has not reached the Worker even once in its first minute stops with an error and the service starts it again: a container created while the computer had no network (right before a sleep, for example) never gets one, only a new container does |
| Reliability | Every message goes through persistent states (received, read, saved, answered, done, or failed), and every item through its own reading state, with limited retries; one broken item never blocks the others, and questions never wait behind a long reading. If a lane stops, the agent disconnects at once and exits with an error, so the service restarts it: the Worker keeps the messages it could not deliver |
| Agent | The code saves, the model interprets: Claude says what your words are for and describes what was read, as structured data that the code checks and writes; to answer, it has read-only tools on coppermind and the recent conversation. Haiku interprets and answers, Sonnet writes the cards; each stands in for the other when an answer cannot be used |
| Links | Short links followed; pages read with Python's HTML parser; public previews (oEmbed) for Instagram, TikTok and YouTube; yt-dlp for YouTube; only public hosts, at most 5 MB, never an address inside your home network: the connection goes to the address that was checked, with the name kept for TLS |
| Audio and video | ffmpeg for the audio and a few frames, whisper.cpp on the processor at low priority, the first half hour at most |
| Documents | poppler for PDFs (the first page as an image, for scans); EPUB, DOCX, ODT, PPTX and ODP with Python's standard library, with limits against archives that unroll beyond measure |
| Large files | MTProto (Telethon) with the bot's token, up to 2 GB, four pieces at a time |
| coppermind | A single SQLite file, shared with the journal so that saving an item and moving its message forward are one transaction: exact filters and full-text search (FTS5). The words of each message about an item are kept apart, so editing a message changes only its own words; item numbers are never reused, and a reading that something newer has overtaken writes nothing |
| Places | EXIF of photos sent as files read in pure Python (JPEG, HEIC); places named in your words, through Claude; Nominatim at most once a second, answers kept in coppermind; place in the text index and in the card for meaning, dates of photos taken by the day they were taken, and a `search_near` tool for distances. A photo too big for Claude, or in HEIC, is shrunk by ffmpeg; a photo is never read whole into memory (at most what Claude accepts, and for the EXIF its first megabyte, plus one more for an HEIC's Exif item) |
| Meaning | One vector per item from its card (title, authors, topics, summary, note, the beginning of what was read), computed by Qwen3-Embedding-0.6B in `llama-server` on the processor, at low priority, over a private UNIX socket; the server starts when needed and stops after ten idle minutes; compared with numpy |

Only links, metadata and extracted text are kept: the sources stay where they are, and your
files stay in the Telegram chat. Downloaded files live in a temporary folder that disappears
right after they are read. What goes to the Claude API is the text of your messages and what
was read; titles and authors of published works (of your documents, or named in your notes) go
to the free catalogues; the places you name and the coordinates of your photos go to
OpenStreetMap's Nominatim; the daily copies of the catalogue go to the folder you choose; nothing
else leaves your computer. Place data © OpenStreetMap contributors, under the ODbL.

The daily copy (`scripts/backup.py`, run by a timer of your user) is taken with SQLite's backup
API while the agent runs, checked, compressed and moved into the folder in one step, readable
only by you; on another disk it goes through a hidden file with a name of its own, private from
the start and removed if the copy fails. The last 14 stay. Then each older copy that still holds a
message forgotten since (`/dimentica`) goes through the agent's own forget, loses the traces and
replaces the old one in one step, keeping its date; the others are not touched. The agent's
journal and coppermind modules need nothing but the standard library for this (numpy only for
meanings). Each copy waits two minutes after the timer fires: after the
computer wakes up, the agent first reconnects and saves what the Worker kept for it meanwhile,
so the copy has it too. To restore one, stop the agent, then
`gunzip -c <copy> > data/coppermind.db`, remove `data/coppermind.db-wal` and `-shm`, and start it
again.

## Make it yours

sazed is the name of the software. Your bot's name, its username and the name it introduces
itself with are yours to choose, and none of them lives in this repository: personal values
and secrets stay in files that git ignores.

The agent runs in a rootless Podman container: everything it needs lives in the image (Ubuntu
packages, plus the few that apt lacks, pinned with their hashes in `pip-requirements.txt`), and
your computer only needs Podman. Messages and texts are in Italian and English, chosen like in
`sazed-bot`.

## License

MIT: see [LICENSE](LICENSE).
