# Guida rapida a LoudStream

Per chi installa e usa LoudStream su Windows. [English version](GUIDE.md)

Il programma è in inglese: qui i nomi dei pulsanti sono scritti come li vedi nella finestra.

## 1. Installazione

1. Scarica `LoudStream_installer.exe` da [Releases](https://github.com/Jasssbo/LoudStream/releases/) e avvialo. Servono i diritti di amministratore e Windows 10 a 64 bit o successivo.
2. L'installer non è firmato, quindi Windows può mostrare "PC protetto da Windows". Se lo hai scaricato dalla pagina qui sopra, scegli **Ulteriori informazioni**, poi **Esegui comunque**.
3. Apri LoudStream.

**Aggiornamento:** chiudi LoudStream (con **Go on without a window**: aprilo, chiudilo e rispondi **No**), avvia il nuovo installer, poi **riapri LoudStream**. Finché non lo fai, nulla viene monitorato. Preset e impostazioni restano.

## 2. Aggiungi gli stream

1. Incolla uno o più indirizzi `http://` o `https://` nel campo in alto e premi **+ Add Stream**. Il limite è di 124 stream.
2. Clicca sul nome in una scheda per cambiarlo.
3. Premi **💾 Save as…** e chiama il preset `Default`: è quello che LoudStream apre all'avvio. Se `Default` è già nell'elenco, selezionalo e premi **💾 Overwrite**.

Per indicare un contatto per ogni stazione, scrivi l'elenco in un file CSV e caricalo con **📂 Open file…**:

```csv
name,url,email
Radio Uno,https://stream.example.com/uno.mp3,tecnico@example.com
Radio Due,https://stream.example.com/due.aac,
```

Vanno bene anche i file salvati da Excel con `;`. LoudStream segnala ogni riga che non può usare.

**Vederli tutti:** premi **▦ Overview**. Ogni stream è un riquadro con il suo nome, il loudness short-term in LUFS e un piccolo fader da -60 a -6. Un riquadro scuro con il fader verde è in onda, rosso con `⚠` è fermo o instabile, giallo con `?` ha un problema non ancora confermato o un canale muto, grigio non è monitorato in questo momento. Clicca un riquadro per vedere forma d'onda (a sinistra), spettro (a destra), motivo e titolo della canzone. Il titolo è quello che la radio invia insieme all'audio, e segue ogni nuova canzone entro pochi secondi.

**Vedere i dettagli:** premi **▤ Meters**. Mostra 16 stream alla volta; scegli gli altri con i pulsanti di pagina, o con Pag su e Pag giù. Un pulsante rosso con `⚠ 2` indica che due stream di quella pagina sono fermi o instabili.

**Due finestre:** premi **⧉ New window** o apri di nuovo LoudStream, per esempio con la panoramica su uno schermo e i misuratori sull'altro. Tutte le finestre mostrano gli stessi stream e le stesse opzioni. Gli stream vengono ricevuti una volta sola.

## 3. Attiva le email

Premi **⚙** per aprire le opzioni.

1. **Global recipients**: chi riceve gli avvisi di tutti gli stream. Compilalo sempre: i messaggi sul PC di monitoraggio vanno solo a loro.
2. Compila **SMTP Host**, **Port**, **Security**, **Username** e **Password** con i dati del tuo fornitore di posta. Alcuni, tra cui Gmail, richiedono una "password per le app" al posto di quella normale.
3. Premi **✉ Send test email** e controlla che l'email **arrivi**, anche nello spam.
4. Spunta **Send alerts by email** ed **Enable alerts (only while LoudStream is monitoring)**, poi premi **✓ Apply**.

Ora la finestra principale deve mostrare **✉ Email alerts: ON while LoudStream is open**.

Ultima prova: aggiungi un indirizzo sbagliato, per esempio `http://example.com/test`. Dopo circa 30 secondi deve arrivare un avviso. Poi rimuovilo.

## 4. Un PC non presidiato

- [ ] Spunta **Keep LoudStream running (start after login and after a crash)** nelle opzioni.
- [ ] Disattiva la sospensione nelle impostazioni di risparmio energia di Windows.
- [ ] Attiva l'accesso automatico a Windows, altrimenti dopo un riavvio LoudStream resta in attesa del login. Usa un account senza diritti di amministratore: chi si siede al PC lo trova aperto.
- [ ] Riavvia il PC una volta e controlla che LoudStream riparta con i tuoi stream.

**Finché il PC è spento o senza connessione, nessuno viene avvisato.** LoudStream segnala l'interruzione quando torna.

## 5. Senza finestra

Per un PC senza schermo, o per risparmiare calcolo. Monitoraggio ed email sono gli stessi.

**Windows**

1. Apri LoudStream una volta, per esempio con Desktop remoto. Carica gli stream con **📂 Open file…**, salvali come `Default` e configura le email (parti 2 e 3).
2. Nelle opzioni spunta **Go on without a window (when the window is closed)**. Spunta anche **Keep LoudStream running (start after login and after a crash)**: così si avvia senza finestra. Windows deve comunque fare il login da solo.
3. Chiudi la finestra e rispondi **Yes**.
4. Riavvia il PC e controlla con la panoramica che ci siano tutti gli stream.

Per vedere o cambiare gli stream apri LoudStream quando vuoi: il monitoraggio continua senza interruzioni. Per fermarlo chiudi l'ultima finestra e rispondi **No**, oppure esegui `LoudStreamHeadless.exe --stop`.

**Server Linux**

Copia `settings.json` e `presets/Default.csv` da `~/.config/LoudStream` di un PC con la finestra. All'avvio il programma monitora `Default.csv`. Se il server ha un desktop, una finestra dello stesso utente mostra e cambia gli stream; premi **💾 Overwrite** per conservare una modifica dopo un riavvio. La password non si può copiare: scrivi `LOUDSTREAM_SMTP_PASS=…` in `~/.config/LoudStream/smtp.env` e proteggi il file con `chmod 600`. Questo servizio lo avvia all'accensione e dopo un crash; adatta i percorsi:

```ini
# ~/.config/systemd/user/loudstream.service
[Service]
ExecStart=%h/LoudStream/.venv/bin/python %h/LoudStream/src/LoudStreamHeadless.py
EnvironmentFile=-%h/.config/LoudStream/smtp.env
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now loudstream
sudo loginctl enable-linger $USER
```

I problemi all'avvio, come una riga inutilizzabile del preset o un errore di battitura in `settings.json`, vengono inviati ai destinatari globali. Dopo un errore simile valgono le ultime impostazioni corrette; se non ce ne sono ancora, il programma termina con un errore. Tutto il resto è in `logs/loudstream.log`.

## 6. Leggere una scheda

| Cosa vedi | Significato |
|---|---|
| Punto verde, `LUFS -18.2` | L'audio è a posto. Il numero è il volume percepito degli ultimi 3 secondi |
| `Φ +0.85` | Correlazione stereo: vicino a +1 è sicura in mono, sotto 0 parte del suono si annulla |
| `CONN…` | Prima connessione in corso |
| `DOWN 01:20` | Non connesso da 1 minuto e 20 secondi |
| `STALL 00:15` | Connesso, ma l'audio non arriva |
| `SILENCE 00:40` | L'audio arriva, ma è sotto la soglia di silenzio |
| `⚠ NO LEFT` o `⚠ NO RIGHT` | Un canale stereo è muto (sinistro o destro) |

Il punto giallo indica un problema non ancora confermato, quello rosso uno stream fermo o instabile. Passa il mouse sul nome per leggere il motivo. **▶** fa ascoltare lo stream su questo PC.

## 7. Se qualcosa non va

| Problema | Cosa fare |
|---|---|
| **⚠ ALERT EMAILS ARE FAILING** in rosso | Leggi il motivo che segue, poi usa **✉ Send test email**. Le email in attesa restano salvate fino a 24 ore e partono quando il server torna a funzionare |
| Uno stream è DOWN ma nel browser si sente | Leggi il motivo sulla scheda. Spesso il certificato è scaduto o manca il login nell'indirizzo |
| Uno stream corretto resta DOWN | Aspetta fino a 5 minuti, oppure rimuovilo e aggiungilo di nuovo |
| Avvisi per musica molto bassa | Abbassa **Silence threshold (LUFS)** o aumenta **Report after a continuous problem of (seconds)** |
| Una stazione usa apposta un solo canale | Togli la spunta a **Also report if one stereo channel is silent for a minute**. Vale per tutti gli stream |
| LoudStream non riparte dopo un riavvio | Controlla l'opzione della parte 4 e che Windows faccia il login da solo |

I log sono in `%LOCALAPPDATA%\LoudStream\logs`: `loudstream.log` per il monitoraggio, `window.log` per le finestre. Lì `usage.csv` registra memoria e thread ogni 10 minuti; contiene solo numeri e orari. Per chiedere aiuto apri una [segnalazione](https://github.com/Jasssbo/LoudStream/issues) con il numero di versione e le righe di log che servono. Le segnalazioni sono pubbliche: togli prima gli indirizzi privati. Non pubblicare mai `settings.json`, la sua copia `settings.last-good.json` o i tuoi preset.

## 8. Cosa LoudStream non è

- Non è un misuratore EBU Mode certificato e non misura picchi o loudness integrata.
- Controlla ciò che riceve questo PC. Un ascoltatore altrove può avere un problema che qui non si vede.

Tutte le regole degli avvisi sono nel [README](../README_ita.md).
