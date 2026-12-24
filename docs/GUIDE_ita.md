# Guida rapida a LoudStream

Per chi installa e usa LoudStream su Windows. [English version](GUIDE.md)

Il programma è in inglese: qui i nomi dei pulsanti sono scritti come li vedi nella finestra.

## 1. Installazione

1. Scarica `LoudStream_installer.exe` da [Releases](https://github.com/Jasssbo/LoudStream/releases/) e avvialo. Servono i diritti di amministratore e Windows 10 a 64 bit o successivo.
2. L'installer non è firmato, quindi Windows può mostrare "PC protetto da Windows". Se lo hai scaricato dalla pagina qui sopra, scegli **Ulteriori informazioni**, poi **Esegui comunque**.
3. Apri LoudStream.

**Aggiornamento:** chiudi LoudStream, avvia il nuovo installer, poi **riapri LoudStream**. Finché non lo fai, nulla viene monitorato. Preset e impostazioni restano.

## 2. Aggiungi gli stream

1. Incolla uno o più indirizzi `http://` o `https://` nel campo in alto e premi **+ Add Stream**. Il limite è di 16 stream.
2. Clicca sul nome in una scheda per cambiarlo.
3. Premi **💾 Save as…** e chiama il preset `Default`: è quello che LoudStream apre all'avvio. Se `Default` è già nell'elenco, selezionalo e premi **💾 Overwrite**.

Per indicare un contatto per ogni stazione, scrivi l'elenco in un file CSV e caricalo con **📂 Open file…**:

```csv
name,url,email
Radio Uno,https://stream.example.com/uno.mp3,tecnico@example.com
Radio Due,https://stream.example.com/due.aac,
```

Vanno bene anche i file salvati da Excel con `;`. LoudStream segnala ogni riga che non può usare.

## 3. Attiva le email

Premi **⚙** per aprire le opzioni.

1. **Global recipients**: chi riceve gli avvisi di tutti gli stream. Compilalo sempre: i messaggi sul PC di monitoraggio vanno solo a loro.
2. Compila **SMTP Host**, **Port**, **Security**, **Username** e **Password** con i dati del tuo fornitore di posta. Alcuni, tra cui Gmail, richiedono una "password per le app" al posto di quella normale.
3. Premi **✉ Send test email** e controlla che l'email **arrivi**, anche nello spam.
4. Spunta **Send alerts by email** ed **Enable alerts (LoudStream must stay open)**, poi premi **✓ Apply**.

Ora la finestra principale deve mostrare **✉ Email alerts: ON while LoudStream is open**.

Ultima prova: aggiungi un indirizzo sbagliato, per esempio `http://example.com/test`. Dopo circa 30 secondi deve arrivare un avviso. Poi rimuovilo.

## 4. Un PC non presidiato

- [ ] Spunta **Keep LoudStream running (start after login and after a crash)** nelle opzioni.
- [ ] Disattiva la sospensione nelle impostazioni di risparmio energia di Windows.
- [ ] Attiva l'accesso automatico a Windows, altrimenti dopo un riavvio LoudStream resta in attesa del login. Usa un account senza diritti di amministratore: chi si siede al PC lo trova aperto.
- [ ] Riavvia il PC una volta e controlla che LoudStream riparta con i tuoi stream.

**Finché il PC è spento o senza connessione, nessuno viene avvisato.** LoudStream segnala l'interruzione quando torna.

## 5. Leggere una scheda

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

## 6. Se qualcosa non va

| Problema | Cosa fare |
|---|---|
| **⚠ ALERT EMAILS ARE FAILING** in rosso | Leggi il motivo che segue, poi usa **✉ Send test email**. Le email in attesa restano salvate fino a 24 ore e partono quando il server torna a funzionare |
| Uno stream è DOWN ma nel browser si sente | Leggi il motivo sulla scheda. Spesso il certificato è scaduto o manca il login nell'indirizzo |
| Uno stream corretto resta DOWN | Aspetta fino a 5 minuti, oppure rimuovilo e aggiungilo di nuovo |
| Avvisi per musica molto bassa | Abbassa **Silence threshold (LUFS)** o aumenta **Report after a continuous problem of (seconds)** |
| Una stazione usa apposta un solo canale | Togli la spunta a **Also report if one stereo channel is silent for a minute**. Vale per tutti gli stream |
| LoudStream non riparte dopo un riavvio | Controlla l'opzione della parte 4 e che Windows faccia il login da solo |

I log sono in `%LOCALAPPDATA%\LoudStream\logs`. Lì `usage.csv` registra memoria e thread ogni 10 minuti; contiene solo numeri e orari. Per chiedere aiuto apri una [segnalazione](https://github.com/Jasssbo/LoudStream/issues) con il numero di versione e le righe di log che servono. Le segnalazioni sono pubbliche: togli prima gli indirizzi privati. Non pubblicare mai `settings.json` o i tuoi preset.

## 7. Cosa LoudStream non è

- Non è un misuratore EBU Mode certificato e non misura picchi o loudness integrata.
- Controlla ciò che riceve questo PC. Un ascoltatore altrove può avere un problema che qui non si vede.

Tutte le regole degli avvisi sono nel [README](../README_ita.md).
