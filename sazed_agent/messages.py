"""Testi dell'agente, una voce per lingua: nessun testo rivolto all'utente sta nel codice.

Stesse regole del catalogo di sazed-bot (worker/src/messages.js): blocchi con le stesse chiavi,
saluto per nome e poi il fatto, nome del comando di stato preso da qui. Per aggiungere una
lingua basta aggiungere un blocco: i test controllano che abbia tutte le chiavi.
"""

def _it_retry(set_aside, sources):
    parts = [f"{set_aside} {'messaggio messo' if set_aside == 1 else 'messaggi messi'} da parte" if set_aside else None,
             f"{sources} {'fonte non letta' if sources == 1 else 'fonti non lette'} per un problema passeggero"
             if sources else None]
    return f"🔁 Da riprovare: {set_aside + sources} ({', '.join(p for p in parts if p)})"


def _en_retry(set_aside, sources):
    parts = [f"{set_aside} {'message' if set_aside == 1 else 'messages'} set aside" if set_aside else None,
             f"{sources} {'source' if sources == 1 else 'sources'} not read because of a passing problem"
             if sources else None]
    return f"🔁 To retry: {set_aside + sources} ({', '.join(p for p in parts if p)})"


MESSAGES = {
    "it": {
        "hello": lambda first=None: f"Ciao {first}" if first else "Ciao",
        "unknown_command": lambda command: f"non conosco il comando {command}.",
        "unsupported": "questo tipo di messaggio non so ancora custodirlo.",
        "no_answer": "non sono riuscito a rispondere a questa domanda: riprova tra poco.",
        "here_it_is": lambda files: "eccolo." if files == 1 else "eccoli.",
        "retry": "Riprova",
        "retrying": "Riprovo.",
        "nothing_to_retry": "Non c'è più nulla da riprovare.",
        "imported_to_retry": "Quelli da riprovare vengono da un'importazione: in chat non hanno un messaggio "
                             "da mostrare. «Riprova tutti» vale anche per loro.",
        "balance": lambda sent, done, working, set_aside, sources, gone, unread: "\n".join(line for line in (
            f"finora mi hai mandato {sent} {'messaggio' if sent == 1 else 'messaggi'}.",
            f"✅ Elaborati: {done}",
            f"⏳ In lavorazione: {working}" if working else None,
            _it_retry(set_aside, sources) if set_aside + sources else "🔁 Niente da riprovare",
            f"⛔ Fonti sparite: {gone} (non esistono più)" if gone else None,
            f"🔒 Fonti che non so leggere: {unread} (esistono ancora: accesso negato, o un formato che non conosco)"
            if unread else None) if line),
        "show_them": "Mostrameli",
        "clean_gone": "Togli le sparite",
        "clean_counted": lambda n: "Una fonte sparita." if n == 1 else f"{n} fonti sparite.",
        "clean_ask": lambda n: (
            "una fonte risulta sparita e non ha parole tue. La ricontrollo un'ultima volta e, se non risponde "
            "più, la tolgo dalla memoria?" if n == 1 else
            f"{n} fonti risultano sparite e non hanno parole tue. Le ricontrollo un'ultima volta e tolgo dalla "
            "memoria quelle che non rispondono più?"),
        "clean_yes": "Sì, procedi",
        "clean_no": "No, lasciale",
        "clean_kept": "Va bene, restano.",
        "cleaning": lambda n: "La ricontrollo." if n == 1 else f"Ne ricontrollo {n}.",
        "clean_started": lambda n: ("ricontrollo la fonte sparita: ti dico com'è andata." if n == 1 else
                                    f"ricontrollo {n} fonti sparite: ti dico com'è andata."),
        "cleaning_already": "Le sto già ricontrollando.",
        "nothing_gone": "Non c'è nessuna fonte sparita da togliere.",
        "clean_done": lambda gone, back, unsure: " ".join(part for part in (
            "fatto: " + ("nessuna fonte è uscita dalla memoria." if not gone else
                         "una fonte sparita è uscita dalla memoria." if gone == 1 else
                         f"{gone} fonti sparite sono uscite dalla memoria."),
            ("Una risponde di nuovo e resta." if back == 1 else f"{back} rispondono di nuovo e restano.")
            if back else None,
            ("Una non si è lasciata controllare e resta." if unsure == 1 else
             f"{unsure} non si sono lasciate controllare e restano.") if unsure else None) if part),
        "retry_all": "Riprova tutti",
        "to_retry": "🔁 Questo è da riprovare.",
        "showing": lambda n: f"Te ne mostro {n}.",
        "older": lambda n: "Ce n'è un altro, più indietro." if n == 1 else f"Ce ne sono altri {n}, più indietro.",
        "further_back": "Più indietro",
        "retrying_many": lambda n: "Riprovo." if n == 1 else f"Ne riprovo {n}.",
        "retrying_imported": lambda n: ("riprovo l'elemento importato: ti dico com'è andata." if n == 1 else
                                        f"riprovo {n} elementi importati: ti dico com'è andata."),
        "retried_imported": lambda read, again, lost: (
            "ho riprovato l'elemento importato: " + ("ora si legge." if read else "la fonte non risponde ancora, "
                                                     "resta da riprovare." if again else "la fonte non si recupera.")
            if read + again + lost == 1 else
            f"ho riprovato i {read + again + lost} elementi importati: " + ", ".join(part for part in (
                ("uno ora si legge" if read == 1 else f"{read} ora si leggono") if read else None,
                ("uno non risponde ancora e resta da riprovare" if again == 1 else
                 f"{again} non rispondono ancora e restano da riprovare") if again else None,
                ("uno non si recupera" if lost == 1 else f"{lost} non si recuperano") if lost else None) if part)
            + "."),
        "balance_command": "bilancio",
        "balance_description": "Quanti messaggi ho elaborato, quanti sono da riprovare",
        "forget_command": "dimentica",
        "forget_description": "In risposta a un messaggio mandato per sbaglio: come se non fosse mai arrivato",
        "forget_how": "per farmi dimenticare un messaggio, rispondigli con /dimentica: ti chiederò conferma.",
        "forget_nothing": "quel messaggio non è fra quelli che custodisco: non c'è nulla da dimenticare.",
        "forget_ask": ("dimentico questo messaggio? Lo tolgo dalla memoria e dalla chat, insieme alle mie "
                       "risposte, come se non fosse mai arrivato."),
        "forget_yes": "Sì, dimenticalo",
        "forget_no": "No, tienilo",
        "forgotten": "Dimenticato.",
        "kept": "Va bene, lo tengo.",
        "nothing_to_forget": "Non c'è più nulla da dimenticare.",
        "forgotten_too_old": ("l'ho dimenticato. Il messaggio ha più di 48 ore e Telegram non mi lascia toglierlo "
                              "dalla chat: puoi cancellarlo tu."),
        "forgotten_still_here": ("l'ho dimenticato, ma Telegram non mi ha lasciato toglierlo dalla chat: puoi "
                                 "cancellarlo tu."),
        "unknown": "di questo non sono riuscito a capire di che cosa parla: scrivimi due parole e le terrò insieme.",
        "unreadable": ("questo non sono riuscito a leggerlo, quindi non so di che cosa parla: scrivimi due "
                       "parole e le terrò insieme."),
        "reel_hint": ("Se Instagram ti lascia scaricare il reel (Condividi → Scarica), puoi anche mandarmelo "
                      "come video."),
        "file_gone": lambda title=None: (
            f"non riesco più a rimandarti {f'«{title}»' if title else 'questo file'}: su Telegram non c'è più."),
        "status": lambda name, pending, failed, kept: (
            f"l'agente {name} è collegato. Messaggi da processare: {pending}, in errore: {failed}. "
            f"Elementi custoditi: {kept}."
        ),
        "failed": lambda attempts: (
            f"non sono riuscito a elaborare questo messaggio dopo {attempts} "
            f"{'tentativo' if attempts == 1 else 'tentativi'}: lo tengo da parte."
        ),
        "status_command": "stato",
    },
    "en": {
        "hello": lambda first=None: f"Hi {first}" if first else "Hi",
        "unknown_command": lambda command: f"I don't know the command {command}.",
        "unsupported": "I can't keep this kind of message yet.",
        "no_answer": "I couldn't answer this question: try again in a little while.",
        "here_it_is": lambda files: "here it is." if files == 1 else "here they are.",
        "retry": "Retry",
        "retrying": "Trying again.",
        "nothing_to_retry": "There is nothing left to retry.",
        "imported_to_retry": "Those to retry come from an import: they have no message to show in the chat. "
                             "“Retry all” works for them too.",
        "balance": lambda sent, done, working, set_aside, sources, gone, unread: "\n".join(line for line in (
            f"so far you have sent me {sent} {'message' if sent == 1 else 'messages'}.",
            f"✅ Processed: {done}",
            f"⏳ In progress: {working}" if working else None,
            _en_retry(set_aside, sources) if set_aside + sources else "🔁 Nothing to retry",
            f"⛔ Sources gone: {gone} (they no longer exist)" if gone else None,
            f"🔒 Sources I cannot read: {unread} (they still exist: access denied, or a format I don't know)"
            if unread else None) if line),
        "show_them": "Show them",
        "clean_gone": "Remove the gone ones",
        "clean_counted": lambda n: "One source gone." if n == 1 else f"{n} sources gone.",
        "clean_ask": lambda n: (
            "one source appears to be gone and has no words of yours. Shall I check it one last time and, if it "
            "no longer answers, remove it from my memory?" if n == 1 else
            f"{n} sources appear to be gone and have no words of yours. Shall I check them one last time and "
            "remove from my memory those that no longer answer?"),
        "clean_yes": "Yes, go ahead",
        "clean_no": "No, leave them",
        "clean_kept": "All right, they stay.",
        "cleaning": lambda n: "Checking it again." if n == 1 else f"Checking {n} again.",
        "clean_started": lambda n: ("I'm checking the source that is gone: I'll tell you how it went." if n == 1 else
                                    f"I'm checking {n} sources that are gone: I'll tell you how it went."),
        "cleaning_already": "I'm already checking them.",
        "nothing_gone": "There is no source gone to remove.",
        "clean_done": lambda gone, back, unsure: " ".join(part for part in (
            "done: " + ("no source left my memory." if not gone else
                        "one source that is gone left my memory." if gone == 1 else
                        f"{gone} sources that are gone left my memory."),
            ("One answers again and stays." if back == 1 else f"{back} answer again and stay.") if back else None,
            ("One could not be checked and stays." if unsure == 1 else
             f"{unsure} could not be checked and stay.") if unsure else None) if part),
        "retry_all": "Retry all",
        "to_retry": "🔁 This one is to retry.",
        "showing": lambda n: f"Showing {n}.",
        "older": lambda n: "There is one more, further back." if n == 1 else f"There are {n} more, further back.",
        "further_back": "Further back",
        "retrying_many": lambda n: "Trying again." if n == 1 else f"Trying {n} again.",
        "retrying_imported": lambda n: ("I'm retrying the imported item: I'll tell you how it went." if n == 1 else
                                        f"I'm retrying {n} imported items: I'll tell you how it went."),
        "retried_imported": lambda read, again, lost: (
            "I retried the imported item: " + ("it can be read now." if read else "its source still doesn't answer, "
                                               "it stays to retry." if again else "its source cannot be recovered.")
            if read + again + lost == 1 else
            f"I retried the {read + again + lost} imported items: " + ", ".join(part for part in (
                ("one can be read now" if read == 1 else f"{read} can be read now") if read else None,
                ("one still doesn't answer and stays to retry" if again == 1 else
                 f"{again} still don't answer and stay to retry") if again else None,
                ("one cannot be recovered" if lost == 1 else f"{lost} cannot be recovered") if lost else None)
                if part) + "."),
        "balance_command": "balance",
        "balance_description": "How many messages I processed, how many to retry",
        "forget_command": "forget",
        "forget_description": "In reply to a message sent by mistake: as if it never arrived",
        "forget_how": "to make me forget a message, reply to it with /forget: I'll ask you to confirm.",
        "forget_nothing": "that message isn't among those I keep: there is nothing to forget.",
        "forget_ask": ("shall I forget this message? I'll remove it from my memory and from the chat, along with "
                       "my replies, as if it never arrived."),
        "forget_yes": "Yes, forget it",
        "forget_no": "No, keep it",
        "forgotten": "Forgotten.",
        "kept": "All right, I'll keep it.",
        "nothing_to_forget": "There is nothing left to forget.",
        "forgotten_too_old": ("I've forgotten it. The message is more than 48 hours old and Telegram won't let me "
                              "remove it from the chat: you can delete it yourself."),
        "forgotten_still_here": ("I've forgotten it, but Telegram didn't let me remove it from the chat: you can "
                                 "delete it yourself."),
        "unknown": "I couldn't tell what this is about: write me a few words and I'll keep them with it.",
        "unreadable": ("I couldn't read this, so I don't know what it is about: write me a few words and I'll keep "
                       "them with it."),
        "reel_hint": ("If Instagram lets you download the reel (Share → Download), you can also send it to me "
                      "as a video."),
        "file_gone": lambda title=None: (
            f"I can't send you {f'“{title}”' if title else 'this file'} back any more: it is gone from Telegram."),
        "status": lambda name, pending, failed, kept: (
            f"the {name} agent is connected. Messages to process: {pending}, failed: {failed}. "
            f"Items kept: {kept}."
        ),
        "failed": lambda attempts: (
            f"I couldn't process this message after {attempts} "
            f"{'attempt' if attempts == 1 else 'attempts'}: I'm keeping it aside."
        ),
        "status_command": "status",
    },
}

# Il comando di stato in ogni lingua del catalogo (/stato, /status), qualunque sia la lingua.
STATUS_COMMANDS = frozenset(f"/{t['status_command']}" for t in MESSAGES.values())
# E quello del bilancio (/bilancio, /balance).
BALANCE_COMMANDS = frozenset(f"/{t['balance_command']}" for t in MESSAGES.values())
# E quello per dimenticare un messaggio mandato per sbaglio (/dimentica, /forget), in risposta a lui.
FORGET_COMMANDS = frozenset(f"/{t['forget_command']}" for t in MESSAGES.values())


def language_for(setting, language_code=None):
    """La lingua giusta: quella fissata, o con "auto" quella dell'app Telegram.

    Una lingua senza testi ricade sull'inglese, come in sazed-bot.
    """
    setting = (setting or "auto").strip().lower()
    lang = (language_code or "")[:2].lower() if setting == "auto" else setting
    return lang if lang in MESSAGES else "en"


def messages_for(setting, language_code=None):
    """I testi nella lingua giusta (language_for)."""
    return MESSAGES[language_for(setting, language_code)]
