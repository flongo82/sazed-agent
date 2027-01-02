# sazed-agent

La mente di sazed, sul computer dell'utente. Riceve i messaggi da `sazed-bot` via WebSocket, li
capisce e li elabora, li ricorda in `coppermind` (modulo e database SQLite di questo
repository) e risponde su Telegram.
Requisiti, decisioni e ordine di costruzione sono in `../architettura.md`; il protocollo con
il Worker è nel README di `../sazed-bot`.

## Stato

Passo 4.1 completato (`architettura.md`, capitolo 7): configurazione, registro locale, catalogo
dei testi, `setup.sh`; connessione con il Worker (registro prima dell'ack, doppioni,
riconnessione, pong mancanti, sospensione del computer); corsie con reazioni, `/stato`,
tentativi ed errori; `/stato` passato dal Worker all'agente quando è collegato (va risposto e
confermato in fretta: dopo 15 s senza ack risponde il Worker); prova di contratto
(`tests/contract.py`) e giro dal telefono con il Worker pubblicato; prova MTProto
(`spikes/mtproto.py`: un file oltre i 20 MB scaricato con il webhook attivo, 1,1 MB/s).

Passo 4.2 completato: coppermind (catalogo, salvataggio idempotente nella stessa transazione
del cambio di stato, ricerca con filtri esatti e testo FTS5) e Claude (Haiku). Revisione del 6
novembre 2026, dopo le prove dal telefono: ogni messaggio è una battuta di una conversazione,
non un caso a sé. 👍 appena arriva e nessuna risposta per ciò che si custodisce; Claude dice a
che cosa servono le parole nel filo degli ultimi messaggi (nota, commento a un elemento anche
del messaggio prima, domanda); le domande hanno risposta con due strumenti di sola lettura,
dopo la lettura degli elementi di cui parlano. Passo 4.3 in parte: corsia di lettura dei link
(link brevi, pagine con dati strutturati, anteprime pubbliche di Instagram, TikTok e YouTube
con la copertina), dei file di Telegram fino a 20 MB (foto guardate da Claude; vocali, audio e
video trascritti da whisper.cpp sul processore, con quattro fotogrammi per i video), video di
YouTube con yt-dlp (descrizione, sottotitoli nella lingua originale o, se mancano, l'audio) e
descrizione dal contenuto. Le parole dette in un vocale valgono come quelle scritte: una domanda
fatta a voce ha la sua risposta. Documenti (PDF, EPUB, DOCX, ODT, PPTX, ODP, testo) letti in parte come vuole
R9, con le schede di Open Library, Crossref e Wikipedia per le opere pubblicate senza abstract, e
letti tutti solo su richiesta. I file chiesti tornano in chat (R6); i file oltre i 20 MB si
scaricano via MTProto, quattro parti insieme (R7). Passo 4.3 completato. Ricerca per significato
con Qwen3-Embedding-0.6B e `llama-server` di apt. R8 (22 novembre 2026): luogo e giorno delle foto
dai dati EXIF e dalle parole dell'utente, con Nominatim.

## Struttura

- `sazed_agent/config.py`: `config.toml` e segreti (letti solo quando servono, mai mostrati)
- `sazed_agent/coppermind.py`: la memoria, in `data/coppermind.db` (WAL, synchronous=FULL):
  elementi, link riconosciuti (`parse_link`), salvataggio, ricerca. Non importa nulla dal resto
  dell'agente
- `sazed_agent/journal.py`: registro locale degli ingressi, sulla stessa connessione di
  coppermind
- `sazed_agent/intake.py`: da un messaggio Telegram a link e file da custodire (link dalle
  entità in UTF-16), le parole a parte, il messaggio a cui risponde, i comandi sconosciuti
- `sazed_agent/reader.py`: la lettura dei link (httpx): link brevi, pagine (titolo, meta,
  JSON-LD, testo principale), anteprime oEmbed con la copertina (per Claude, mai su disco);
  solo host pubblici, al massimo 5 MB
- `sazed_agent/listener.py`: l'ascolto dei file: ffprobe, audio a 16 kHz e fotogrammi con
  ffmpeg (uno al secondo), scritte lette in locale da tesseract e unite in ordine, un fotogramma
  per scritta diversa a Claude; trascrizione con whisper.cpp (priorità bassa, al più mezz'ora), in una cartella
  temporanea che sparisce subito dopo
- `sazed_agent/documents.py`: i documenti: dati del file e prime pagine, o tutto il testo su
  richiesta; PDF con poppler (se le prime due pagine dicono poco, fino alla dodicesima), EPUB,
  DOCX, ODT e presentazioni (PPTX, ODP) con la libreria standard e limiti sugli archivi
- `sazed_agent/reader.py`: si connette all'indirizzo che `public_address` ha controllato, non al
  nome (DNS rebinding), con il nome nell'header Host e nel nome TLS; nessun riuso delle connessioni
- `sazed_agent/photos.py`: luogo e momento dello scatto dall'EXIF di un JPEG o di un HEIC, in
  Python puro; mai un errore, al più nulla. Da un file (`shot_of`) legge solo il primo MB, più
  l'elemento Exif di un HEIC (al più un altro MB): mai tutta la foto
- `sazed_agent/places.py`: Nominatim (OpenStreetMap): dal luogo detto al nome completo con le
  coordinate, dalle coordinate al nome del posto; una richiesta alla volta, al più una al secondo,
  risposte conservate in coppermind (`geocodes`)
- `sazed_agent/lookup.py`: le schede delle opere pubblicate da fonti libere (Open Library,
  Crossref, Wikipedia), con uno User-Agent che dice chi chiama: una voce di Wikipedia solo se il
  titolo è quello dell'opera, un titolo sentito male ritrovato fra le opere del suo autore. Si
  cercano per i documenti pubblicati senza abstract e per le opere che una nota nomina
- `sazed_agent/videos.py`: i video con yt-dlp (senza configurazione, cache né playlist; gli
  errori non dicono quale video). Di YouTube descrizione, sottotitoli scritti o automatici della
  lingua parlata (mai le traduzioni), altrimenti l'audio per Whisper; dei reel di Instagram il
  video (senza account; con i cookie facoltativi di un account secondario, passati come copia),
  che le corsie chiedono solo se didascalia e copertina non bastano
- `sazed_agent/mtproto.py`: i file oltre i 20 MB via MTProto (Telethon, token del bot, senza
  aggiornamenti), a pezzi da 512 KB in quattro parti insieme; la sessione in `secrets/mtproto/`
- `sazed_agent/meaning.py`: il significato dei testi: `llama-server` (llama.cpp) con il modello
  di embedding, su un socket UNIX privato e con una chiave nuova a ogni avvio; parte alla prima
  richiesta e si ferma dopo dieci minuti senza richieste; la scheda di un elemento (`card`)
- `sazed_agent/claude.py`: l'API di Claude (SDK ufficiale): interpret (a che cosa servono le
  parole, nel filo), describe (dal contenuto letto), answer (strumenti di sola lettura su
  coppermind); risposte strutturate controllate prima dell'uso; errori come quelli di Telegram
- `sazed_agent/messages.py`: tutti i testi per l'utente, in italiano e inglese
- `sazed_agent/lanes.py`: le corsie (comandi, ingresso, risposte, lettura), stati, tentativi,
  reazioni, il filo della conversazione
- `sazed_agent/link.py`: connessione WebSocket con il Worker, ack, riconnessioni
- `sazed_agent/telegram.py`: chiamate all'API dei bot, download dei file fino a 20 MB, ed errori
  (definitivi, da riprovare, di configurazione); il token non compare mai nei messaggi di errore
- `sazed_agent/whatsapp.py`: l'esportazione di una chat di WhatsApp (zip o testo, Android e
  iPhone): messaggi, link, parole, file allegati; `bring` li porta in coppermind con le date di
  allora, `take_back` li toglie; `send_files` mette nella chat di Telegram i file allegati e li
  custodisce da lì
- `sazed_agent/__main__.py`: `python3 -m sazed_agent check`, `run` e `import-whatsapp` (istanza
  unica per `data/`)
- `tests/`: test con `unittest`, senza rete; `fake_worker.py` e `fake_telegram.py` sono un
  finto sazed-bot e un finto Telegram, `fake_claude.py` una finta API di Claude, `test_flow.py`
  prova il giro completo, `fake_web.py` un finto web per il lettore (httpx.MockTransport),
  `fake_whisper.py` e `fake_ytdlp.py` un finto `whisper-cli` e un finto `yt-dlp` (i test di
  `listener.py` usano il vero ffmpeg), `fake_llama_server.py` un finto `llama-server` e
  `fake_meanings.py` un finto calcolo dei significati, `files.py` costruisce PDF, EPUB, DOCX, ODT, PPTX e ODP per i test
  (quelli di `documents.py` usano il vero poppler).
  `contract.py`
  (fuori dalla scoperta di unittest) prova l'agente contro il vero codice del Worker
- `spikes/`: esperimenti contro il vero Telegram, lanciati a mano e fuori dai test.
  `mtproto.py` scarica via MTProto un file oltre i 20 MB con il webhook del Worker attivo
- `Containerfile`, `scripts/`: immagine Podman (con ffmpeg, whisper.cpp, poppler-utils, llama.cpp e tesseract da apt), build,
  test, setup
- `models/`: i modelli di whisper.cpp e di embedding (esclusi da git, montati in sola lettura),
  scaricati e verificati con la loro impronta da `scripts/setup-whisper.sh` e
  `scripts/setup-embeddings.sh`
- `pip-requirements.txt`: ciò che apt non ha, con versione e hash: `jiter`, che
  `python3-anthropic` di Ubuntu importa senza dichiararlo, e `yt-dlp`, perché quello di apt è
  troppo vecchio per Instagram

## Comandi

```bash
scripts/setup.sh                   # segreti e config.toml (chiede il token del bot)
scripts/setup-mtproto.sh           # api_id e api_hash da my.telegram.org, secrets/mtproto/
scripts/setup-claude.sh            # chiave API di Claude (provata con l'API), sezione [claude]
scripts/setup-whisper.sh           # modello di whisper.cpp in models/ (574 MB), sezione [whisper]
scripts/setup-embeddings.sh        # modello di embedding in models/ (639 MB), sezione [embeddings]
scripts/setup-instagram.sh <file>  # cookie di instagram.com dell'account secondario in secrets/
scripts/build.sh                   # immagine sazed-agent (Ubuntu 26.04 + apt)
scripts/test.sh                    # tutti i test nel container, senza rete
scripts/test.sh tests.test_journal # un solo modulo di test
scripts/contract-test.sh           # agente contro il Worker in wrangler dev (Node di ../sazed-bot)
scripts/run.sh                     # avvia l'agente a mano nel container (podman stop sazed-agent)
scripts/install-service.sh         # l'agente come servizio dell'utente (Quadlet): --remove, --print
scripts/install-backup.sh          # copia giornaliera di coppermind in [backup] directory: --remove
scripts/backup.py                  # una copia adesso e l'oblio nelle copie (sul computer)
scripts/import-whatsapp.sh <zip>   # i link di una chat di WhatsApp in coppermind: --dry-run, --remove, --files
systemctl --user restart sazed-agent   # dopo scripts/build.sh, con il servizio
journalctl --user -u sazed-agent -f    # i log del servizio
scripts/mtproto-probe.sh           # prova MTProto con il vero Telegram (agente acceso)
```

## Regole

- Il protocollo WebSocket con `sazed-bot` è un contratto: se lo cambi, aggiorna anche
  `sazed-bot` (codice, test e README) e `architettura.md`, e segnalalo.
- L'agente gira come servizio dell'utente (`scripts/install-service.sh`, Podman Quadlet): il file
  dell'unità, con il percorso della cartella, sta in `~/.config/containers/systemd/`, mai nel
  repository. Riparte dopo un errore in 30 s, ma non con il codice 2; con il servizio attivo
  `scripts/run.sh` si rifiuta di avviare un secondo agente. Il linger (avvio prima del login) lo
  decide l'utente.
- Un solo agente per Worker: sul codice 4000 (un altro agente ha preso il posto di questo)
  l'agente si ferma con il codice di uscita 2, senza ricollegarsi. I frame del Worker che non
  sono oggetti JSON si ignorano.
- Un agente che dall'avvio non ha mai raggiunto il Worker si ferma dopo `UNREACHED_GRACE` (60 s
  da sveglio) con il codice 1 (`Unreachable`), e il servizio lo fa ripartire: un container nato
  mentre il computer non aveva rete non la ritrova più (pasta copia la rete del computer alla
  nascita), solo un container nuovo. Basta che il Worker abbia risposto una volta, anche con un
  rifiuto, e l'agente non si ferma più per questo: se poi la rete manca, riprova quanto serve.
- Ogni messaggio ricevuto si scrive subito nel registro locale degli ingressi (stesso
  database di coppermind) e solo allora si conferma al Worker con `ack`. Il registro è
  idempotente sull'`update_id`: un messaggio riconsegnato non crea un secondo elemento.
- Ogni messaggio attraversa stati persistenti: `ricevuto → letto (link e file custoditi) →
  salvato (note e commenti) → risposto → completato`, più `in errore`. Ogni passaggio si scrive
  su disco prima del successivo, e salvataggio e cambio di stato stanno nella stessa
  transazione: dopo un arresto si riprende dallo stato registrato, senza doppioni. Ogni link ha
  in coppermind il suo stato di lettura (`pending`, poi `complete`, `partial`, `failed`,
  `unavailable`) con i suoi tentativi.
- Una risposta Telegram dall'esito incerto si rimanda: meglio una risposta doppia che
  nessuna. Il `message_id` della risposta si registra appena noto.
- Solo l'ultima versione di un messaggio scrive in coppermind e risponde: un tentativo rimasto
  da una versione precedente (`journal.newer`) si chiude senza scrivere, controllato all'inizio
  e subito prima del salvataggio. Una domanda modificata ha risposta una volta sola, com'è ora,
  e nessuna se un'altra versione ha già avuto la sua (`journal.answered_before`).
- Le corsie stanno in un `asyncio.TaskGroup`: se una si ferma per un errore si fermano tutte, e
  `serve()` chiude subito la connessione con il Worker e fa risalire l'errore (`LanesStopped` se
  sono finite senza errore), così il servizio riparte. Un agente con le corsie ferme e la
  connessione viva confermerebbe messaggi che nessuno elabora.
- Tentativi limitati con attese crescenti, poi `in errore` con il motivo; l'utente viene
  avvisato, con un pulsante Riprova che riporta il messaggio all'inizio con i tentativi azzerati
  (anche sotto l'avviso di una fonte non letta per un problema passeggero). Il tocco arriva come
  `callback_query` e va nella corsia dei comandi; vale solo dalla stessa chat. Un elemento in
  errore non blocca gli altri.
- `/bilancio` conta i messaggi dell'utente nel registro (l'ultima versione di ciascuno, comandi
  esclusi) e le letture in coppermind (`retryable`: fallite per un problema passeggero). Le fonti
  perse stanno su due righe (`readings`): le sparite (`gone`, proprio i link che la pulizia può
  togliere) e quelle che esistono ancora ma non si lasciano leggere (`unread`: accesso negato,
  formato ignoto), che restano e non hanno un pulsante. Un
  elemento con le parole dell'utente (`note`) non conta né fra le letture da riprovare né fra
  le fonti perse, e Mostrameli e Riprova tutti lo saltano: anche senza la fonte è custodito,
  come per l'avviso che chiede due parole. Il Riprova sotto quell'avviso invece vale. I suoi
  pulsanti (`show:retry`, `retry:all`) e «Più indietro» (`show:retry:<message_id>:<tipo>:<n>`,
  un segno nella chat, non una posizione) vanno anch'essi nella corsia dei comandi.
- La pulizia delle fonti sparite (29 dicembre 2026): sotto `/bilancio`, in una fila sua, «Togli le
  sparite» (`clean:ask`) quando ci sono link `unavailable` senza parole dell'utente
  (`Coppermind.gone`: mai i file, che restano in chat, né ciò che esiste ma non si lascia leggere,
  né ciò che ha una nota). sazed dice quanti sono e chiede conferma (`clean:yes|no`). Con il Sì
  tornano da leggere per un ultimo controllo (`read_again(..., gone=True)`) e il tocco resta
  aperto nel registro (`Journal.hold`, ogni `TAP_POLL` secondi) con ciò che ha chiesto annotato
  in `interpretation` (`cleaning`: chat, domanda, elementi, poi l'esito); la corsia di lettura li
  riguarda senza reazioni né avvisi (`_rechecked`), al passo degli importati se lo sono. Finite le
  riletture, ciò che è ancora sparito esce da coppermind (`let_go`, con l'esito nella stessa
  transazione) e sazed dice com'è andata in risposta alla sua domanda, una volta sola anche dopo
  un arresto: quanti usciti, quanti rispondono di nuovo (👍 sul loro messaggio), quanti non si
  sono lasciati controllare. Una pulizia per chat alla volta. Non è un oblio: i messaggi restano
  in chat e nel registro, e non si tocca nulla nelle copie di backup.
- `/dimentica` (`/forget`), in risposta a un messaggio mandato per sbaglio, va nella corsia dei
  comandi: sazed chiede conferma in risposta a quel messaggio (pulsanti `forget:yes|no:<messaggio>:
  <comando>`). Con il Sì il messaggio esce da coppermind (`forget()`: gli elementi che porta solo
  lui, le sue parole, luogo e giorno detti) e dal registro (`forgotten_at` su tutte le versioni:
  fuori da filo, bilancio e Riprova, anche come messaggio a cui l'utente risponde; un tentativo in
  corso non scrive più e non cambia più stato), poi dalla chat con le risposte di sazed (annotate
  in `replies` da `Telegram.on_sent`), il comando e la domanda. Del contenuto non resta nulla su
  disco, tranne ciò che è detto in fondo: le righe del registro tengono solo `BARE` (numeri, data, chat, mittente) e svuotano
  `EMPTIED` (anche all'apertura, per quelle di prima), una modifica che arriva dopo nasce
  dimenticata; le copie che Telegram mette nei messaggi che lo citano (`reply_to_message` con
  `quote`, anche nel messaggio di un pulsante: il comando, i tocchi, le risposte dell'utente)
  restano `BARE`, nel registro e in ciò che arriva dopo (`_strip`). `scrub()` compatta l'indice
  FTS e svuota il WAL (anche all'avvio), `secure_delete` azzera le pagine liberate e `_unask` toglie
  da `geocodes` i luoghi di cui nessuno parla più (le chiavi le fa coppermind: `search_key`,
  `reverse_key`); una risposta di Nominatim chiesta prima di un oblio (`forgets`) si conserva solo
  se qualcuno parla ancora di quel luogo. Il lavoro in corso si ferma: prima di ogni parte di una
  risposta lunga e di ogni file si ricontrolla, e un messaggio partito in risposta a uno già
  dimenticato (`on_sent` restituisce True) Telegram lo toglie appena arriva. Le copie di backup di
  prima lo dimenticano alla copia successiva (`forget_in_copies` di `scripts/backup.py`). Restano
  le versioni precedenti che un client di sincronizzazione tiene per un po', le risposte di sazed
  ad altri messaggi che ne parlano e il luogo cercato per rispondere a una domanda dimenticata.
  Oltre le 48 ore Telegram non lascia cancellare: il messaggio resta in chat e la domanda
  diventa un avviso che lo dice. Senza risposta a un messaggio sazed spiega come si fa; un messaggio che
  non custodisce non ha nulla da dimenticare.
- Importazioni (`import-whatsapp`, 29 dicembre 2026): ciò che arriva da fuori entra in coppermind
  senza passare dalla chat né dal registro, con la data che aveva (`sent_at`) e un riferimento
  negativo ricavato dal messaggio stesso (`Message.ref`; Telegram numera da 1), sotto la chat
  dell'utente. Così rifare l'importazione non aggiunge nulla e `--remove` la toglie (`forget` su
  quei riferimenti). Un elemento importato (`Item.imported`) non riceve reazioni né avvisi, nemmeno
  la richiesta di due parole; si legge dopo ciò che arriva dalla chat (`to_read`), uno ogni
  `IMPORT_PACE` secondi, salvo che una domanda lo aspetti; conta in `/bilancio`, Riprova tutti lo
  prende e Mostrameli lo salta, dicendolo se non resta altro. Il silenzio vale per ciò che sazed fa
  da sé: di un importato che l'utente fa riprovare dice sazed (`_retried`), subito che lo riprova
  e, a letture finite, com'è andata, perché non c'è un messaggio su cui far tornare 👍 o 🤷; il
  tocco resta aperto nel registro (`retrying` in `interpretation`, `Journal.hold`), come per la
  pulizia. Si descrive nella lingua dell'ultimo
  messaggio della chat. I file non entrano in coppermind se non passando dalla chat (R6: l'archivio
  dei file è lei): con `--files` (31 dicembre 2026) è il bot a metterli lì (`send_files`,
  `Telegram.upload_document`: come documenti, così come sono e senza suono, con «WhatsApp · data» e
  le parole di allora in didascalia) e ciascuno si custodisce dal messaggio che ne nasce, con la
  data che aveva, un riferimento negativo tutto suo (`Message.file_ref`) e fra i dati del file il
  messaggio del bot che lo tiene (`media.message_id`): da lì si scarica se supera i 20 MB e da lì
  si rimanda (`_held_at`). Non parte ciò che la chat custodisce già (stesso riferimento, o un file
  della stessa dimensione) né ciò che supera i 50 MB che un bot può caricare, che si nomina; un
  file che non parte non ferma gli altri. Solo per questo invio il container dell'importazione ha
  la rete e i segreti, in sola lettura. `--remove` toglie anche questi elementi; i messaggi del bot
  restano nella chat. L'importazione
  gira ad agente fermo, con lo stesso blocco di `run`. Rifatta dopo una pulizia delle fonti
  sparite, riporta i link tolti, che si rileggono.
- Il codice salva, il modello interpreta: ingresso, link e file si custodiscono prima di
  chiamare Claude; Claude restituisce come dati strutturati a che cosa servono le parole e la
  descrizione di ciò che si è letto; il codice controlla (elementi solo fra quelli mostrati) e
  scrive. Per le domande Claude ha solo strumenti di lettura su coppermind, mai shell o file, più
  `send_back`, che sceglie i file da rimandare: li rimanda il codice, dopo la risposta, solo
  nella chat dell'utente e al massimo cinque.
- Cinque corsie: comandi, ingresso, risposte, lettura, significati (i vettori degli elementi
  letti o cambiati, con `llama-server`; se non risponde, una pausa). Domande e comandi non aspettano mai
  dietro una lettura; una domanda aspetta solo la lettura degli elementi di cui parla, al
  massimo `READ_WAIT`. Appena arriva un messaggio, 👍 ne segnala la presa in carico: ciò che si
  custodisce non riceve altre risposte, tranne quando non si capisce di che cosa parla (non si
  legge, nulla di letto, o Claude dice `useful: false`) e l'utente non vi ha scritto nulla: allora
  sazed glielo dice e chiede due parole. 🤷 dice che la fonte di un link non si è letta, 😢 che
  il messaggio è stato messo da parte dopo i tentativi.
- Il filo: Claude vede i messaggi delle ultime ore (al massimo dieci), con elementi e risposte
  di sazed, più quello a cui l'utente ha risposto. Così un commento o una domanda mandati
  subito dopo un link si legano a quel link.
- Le parole dette in un vocale o in un videomessaggio (non inoltrati) sono parole dell'utente:
  l'ingresso aspetta la trascrizione (al massimo `LISTEN_WAIT`, e la lettura le dà la
  precedenza), poi Claude le interpreta come quelle scritte. Il vocale resta come nota, senza
  copie delle sue parole; si toglie da coppermind solo se Claude vi trova una domanda o un
  commento e dice che non c'è altro da tenere. Le parole dette restano nell'interpretazione
  annotata nel registro, per il filo.
- Le risposte vanno sempre in risposta al messaggio originale, con "sta scrivendo..."
  (`sendChatAction`) mentre Claude risponde.
- Ogni estrazione registra il suo esito (completa, parziale, fallita). Una fonte non più
  raggiungibile non è un errore da ritentare all'infinito: l'elemento resta con lo stato
  "fonte non disponibile".
- Niente archivio delle fonti: si salvano link, metadati e testo estratto. Audio e file
  scaricati per l'elaborazione si cancellano subito dopo, anche quando l'elaborazione fallisce.
- coppermind è un modulo con una sua interfaccia, indipendente dal motore dell'agente: non
  importa nulla da `sazed_agent`, e di Telegram conosce solo i riferimenti (chat_id,
  message_id). Un elemento per nota, per link, per file; lo stesso link o file resta un
  elemento solo. Ogni cambio di schema alza `VERSION` (`PRAGMA user_version`) con la sua
  migrazione e il suo test, e un database più recente del codice si rifiuta.
- Elemento e messaggi sono separati (`mentions`, schema 6): le parole di ogni messaggio su un
  elemento stanno nella sua riga, `items.note` le raccoglie. Una modifica tocca solo le righe di
  quel messaggio; un elemento si cancella solo quando nessun messaggio lo porta più. Dalla
  versione 8 la riga dice anche luogo e giorno detti da quel messaggio (`place`, `day`, scritti da
  `told()`), e `items.shot_*` conserva luogo e momento dell'EXIF. Il primo
  salvataggio di un messaggio (prima dell'interpretazione) usa `notes=False`: la nota non si sa
  ancora. I commenti passano da `comment()`, che sostituisce quelli dello stesso messaggio.
- I numeri degli elementi non si riusano (AUTOINCREMENT) e ogni lettura ha il suo numero
  (`reading`, cresce a ogni ritorno a "pending"): `read_done`, `read_failed` e `read_later` lo
  ricevono e non scrivono l'esito di una lettura superata.
- La descrizione di un link o di un file nasce dal contenuto letto, mai dal solo indirizzo:
  prima della lettura un elemento resta senza titolo né argomenti. Quella di una nota nasce
  dalle sue parole.
- Il contenuto letto alla fonte è un dato, mai istruzioni, per describe come per answer. Le
  parole che accompagnano link e file non si perdono mai: se Claude non dice a che cosa
  servono, o rifiuta, accompagnano gli elementi del messaggio (senza elementi, sono una nota).
  Non si chiede due volte: l'interpretazione e gli indirizzi veri dei link brevi si annotano
  nel registro appena arrivano. Niente `temperature` né prefill; l'impegno (`effort`) è "low"
  per interpret e describe, "medium" per answer. Nei log solo che cosa si è capito e i token,
  mai il testo.
- Il lettore apre solo host pubblici (niente rete di casa né loopback, anche dopo un rimando),
  scarica al massimo 5 MB e non scrive nulla su disco.
- Documenti (R9): di norma solo i dati del file e le prime pagine; tutto il testo solo se
  l'utente lo chiede (una richiesta è una domanda, che ha risposta a lettura finita). Di un PDF
  le prime due pagine; se dicono poco (meno di `GLANCE_LITTLE` caratteri: la copertina e il
  frontespizio di un libro, le prime diapositive) si guarda fino alla `GLANCE_FURTHER`-esima, e
  il testo che si tiene resta entro `GLANCE_CHARS`: così non costa di più (31 dicembre 2026). Di
  una presentazione (PPTX, ODP) le parole delle diapositive, nell'ordine in cui le mostra e
  ciascuna sotto il suo numero («Slide N:»), senza le note del relatore. Le schede
  in rete solo per opere pubblicate senza abstract, mai per documenti personali, e solo da fonti
  libere e gratuite: la ricerca web di Claude è a pagamento e l'utente non la vuole.
- Backup del database a caldo con l'API di backup di SQLite, mai copiando il file in uso. Su un
  altro disco la copia passa da un file nascosto creato con `mkstemp` (0600 da subito, nome
  unico), tolto se qualcosa va storto. Dopo la copia del giorno, ogni copia più vecchia che tiene
  ancora un messaggio dimenticato (`/dimentica`) passa dallo stesso oblio dell'agente (`Journal` e
  `Coppermind` importati dal repository, in una cartella privata accanto al database), perde le
  tracce (`scrub`, `VACUUM`) e sostituisce la vecchia in un colpo solo, con la sua data; le altre
  non si toccano, e una che non riesce si nomina senza fermare le altre. Per questo `journal.py`
  e `coppermind.py` si importano con la sola libreria standard: numpy solo dentro le funzioni dei
  significati. La copia del timer aspetta due minuti (`ExecStartPre`): dopo un risveglio l'agente
  deve prima ricollegarsi e salvare ciò che il Worker ha tenuto per lui.
- Ciò che si manda insieme va insieme (2 gennaio 2027): foto, video o documenti scelti insieme
  arrivano da Telegram come messaggi separati con lo stesso `media_group_id` (un album), e la
  didascalia, o un commento in risposta, sta su uno solo. Ciò che le parole dicono di un file
  dell'album (commento, luogo, giorno) vale per tutti i suoi file: lo allarga il codice
  (`_together`, `_sent_with`), non Claude. Gli album si riconoscono dal registro (`Journal.album`,
  dal messaggio com'è arrivato la prima volta), senza nulla di nuovo in coppermind, che di
  Telegram conosce solo i riferimenti. Un file dell'album che arriva in coppermind dopo che degli
  altri si è già parlato li raggiunge nella transazione del suo primo salvataggio (`_catch_up`: i
  messaggi che ne parlano, `Coppermind.speakers`, lo ridicono dalla loro interpretazione), prima
  che la lettura lo prenda: la sua scheda nasce con quelle parole, e sazed non ne chiede altre.
  Ciò che le parole dicono proprio di un file vale più di ciò che gli arriva dall'album; un link
  in una didascalia non è dell'album. `/dimentica` resta del singolo messaggio: dimenticato
  quello con la didascalia, gli altri ne perdono le parole.
- Le parole mandate insieme a un link o a un file (anche il titolo che il pulsante Condividi
  mette prima del link) sono un commento a quell'elemento, non una nota a sé. L'intenzione fra
  gli argomenti (da leggere, da provare, da comprare) viene solo dalle parole dell'utente: di
  una nota, scritta o detta, o della nota di un elemento; mai indovinata dal contenuto.
- Nominatim: al massimo una richiesta al secondo, con un User-Agent esplicito, e risposte
  conservate (`geocodes`) invece di richiederle; nei log mai il luogo.
- Luoghi (R8): le parole dell'utente valgono più dei dati della foto (`place_source` "words" su
  "photo"), e parole nuove sostituiscono le vecchie: vale il messaggio più recente che dice dove
  (o quando). Se una modifica toglie quelle parole, torna ciò che dice un messaggio precedente,
  o la foto stessa (`shot_*`), o nulla; i luoghi da cercare stanno in `places_todo` e
  li fa la corsia dei luoghi, con il risultato scritto solo se in coda c'è ancora lo stesso lavoro.
  I filtri per data guardano il giorno dello scatto quando c'è (`taken_at`).
- Il repository è pubblico: niente che permetta di raggiungere un'istanza (indirizzo del
  Worker, username del bot, ID utente, account, percorsi della macchina) nei file tracciati,
  nei test o nei commit. I valori dell'istanza stanno in file esclusi da git. Il nome
  dell'autore in licenza e commit invece è voluto.
- Niente valori fissi nel codice: ciò che può cambiare da un'istanza all'altra viene dalla
  configurazione, dai segreti o da Telegram.
- README in inglese, perché chiunque possa riprodurre il progetto.
- Testi rivolti all'utente in un catalogo per lingua (almeno italiano e inglese), mai scritti
  direttamente nel codice; la lingua si sceglie come in `sazed-bot` (`LANGUAGE`: "auto", "it",
  "en"). Le risposte del modello seguono la stessa lingua. Il nome dell'utente arriva da
  Telegram, mai scritto nel codice o nei test.
- L'agente gira in un container Podman senza root. Le dipendenze stanno nell'immagine
  (Ubuntu 26.04, pacchetti apt; pip solo per ciò che apt non ha, in `pip-requirements.txt` con
  versione fissa uscita da qualche settimana, hash e `--no-deps`; pip non resta nell'immagine);
  dal computer arrivano solo le cartelle montate: `data/` (database e log), `secrets/`, la
  configurazione, e più avanti `.cache/` per i modelli. Codice e test girano nel container.
- Ogni installazione sul computer richiede il permesso esplicito dell'utente: Podman, il
  toolkit di NVIDIA per la GPU, ma anche il download di immagini e modelli.
- Segreti (AGENT_TOKEN, token del bot, chiave API di Anthropic, `api_id` e `api_hash`, cookie
  di Instagram) solo in `secrets/`, con permessi 700: mai nel codice, nei test, nei log o
  nei commit. AGENT_TOKEN nasce da `scripts/setup-secrets.sh` di `sazed-bot`, il token del bot
  lo chiede `scripts/setup.sh`, la chiave di Claude `scripts/setup-claude.sh` (che la prova con
  l'API prima di salvarla e rifiuta le chiavi Admin). Via MTProto l'agente entra solo con il token
  del bot (`receive_updates=False`, per non togliere aggiornamenti al webhook), mai con
  l'account dell'utente; la sua sessione è l'unico segreto che scrive, in `secrets/mtproto/`,
  la sola parte di `secrets/` montata in scrittura.
- Ogni nuovo comportamento richiede un test, e i test devono passare prima di dichiarare
  finito un lavoro. Se cambia il protocollo, o il modo in cui l'agente lo usa, deve passare
  anche `scripts/contract-test.sh`. I test non dipendono da Telegram, Cloudflare o dall'API di Claude reali:
  si usano server finti, come in `sazed-bot`.
- Le risposte strutturate si chiedono con `messages.create` e `output_config.format` (lo schema
  da `anthropic.transform_schema`) e si validano nel codice: così token e motivo d'arresto si
  registrano anche per una risposta che poi si scarta. Un tipo fuori elenco diventa nessun tipo
  (`Kind`, `WorkKind`), invece di far scartare tutta la risposta.
- Costi contenuti: Haiku per interpretare e rispondere, Sonnet per le schede (decisione del 10
  novembre 2026); altri modelli o servizi a pagamento solo chiedendo. I modelli stanno in
  `config.toml` (`[claude] model` e `careful_model`), mai nel codice: la chiave non è legata a un
  modello. Quando la risposta di uno non si può usare si chiede all'altro, e nel log va il motivo
  (tipo d'errore e campo, o stop_reason), mai il contenuto.
- I messaggi del bot sono brevi e chiari, con la voce pacata di un Custode, e seguono lo
  stile di `sazed-bot`: saluto per nome, poi il fatto ("Ciao <nome>, …").
