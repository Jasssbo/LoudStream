# LoudStream

Monitor in tempo reale per un massimo di 124 stream audio HTTP (MP3/AAC), pensato per radio e web radio.
Mostra forma d'onda, spettro, loudness short-term e correlazione stereo di ogni stream, e invia un'email quando uno stream cade, resta in silenzio o diventa instabile.

![Python](https://img.shields.io/badge/Python-3.12+-blue.svg)
![Version](https://img.shields.io/badge/Version-1.2-orange.svg)
![Platform](https://img.shields.io/badge/Platform-Windows-lightgrey.svg)
![Platform](https://img.shields.io/badge/Platform-Linux-lightgrey.svg)
![License](https://img.shields.io/badge/License-GPLv3-blue.svg)

**[Guida rapida](docs/GUIDE_ita.md)** · [Elenco delle versioni](CHANGELOG.md) · [Sicurezza](SECURITY.md) (in inglese)

---

## Funzionalità

- **Fino a 124 stream stereo insieme**, 16 per pagina, caricati da preset CSV. Funzionano anche i file salvati da Excel con `;`, e ogni riga inutilizzabile viene segnalata.
- **Loudness short-term** (3 s, LUFS) con pesatura K ITU-R BS.1770, colorata rispetto a un target a scelta (EBU R128, AES77, Spotify, YouTube e altri).
- **Correlazione stereo**, forma d'onda e spettro logaritmico a 256 punti (20 Hz - 20 kHz).
- **Allarmi per caduta, silenzio e instabilità** via email, descritti sotto.
- **Ascolto** di ogni stream tramite `ffplay`.
- **Panoramica** di tutti gli stream in una schermata: nome, livello e un piccolo fader per ciascuno, giallo o rosso se c'è un problema, con i dettagli di uno stream a portata di clic.
- **Quante finestre vuoi, o nessuna**: il monitoraggio è un programma a sé, `LoudStreamHeadless`. Le finestre lo mostrano e lo comandano soltanto.
- **Segreti negli indirizzi degli stream** (login, `?token=…` e simili) esclusi da email, log e finestra. Una chiave che fa parte del percorso non è riconoscibile.
- **Password SMTP protetta**: DPAPI su Windows, portachiavi di sistema su Linux. Se nessuno dei due funziona, LoudStream chiede conferma prima di salvarla in chiaro.

## Allarmi

> **Gli allarmi partono solo mentre LoudStream sta monitorando**: con una finestra aperta, oppure senza se **Go on without a window** è attivo. Se il PC è spento o senza connessione, nessuno può essere avvisato finché non torna.

### PC non presidiato (installer Windows)

Attiva **Options → Keep LoudStream running**. Un secondo piccolo programma, `LoudStreamWatchdog.exe`, da quel momento

- avvia LoudStream entro circa due minuti dal login, con gli ultimi stream aperti;
- lo riavvia se è andato in crash o se per un minuto non controlla più gli stream;
- comunica ai *destinatari globali* da quando a quando nulla è stato monitorato, oppure che LoudStream non si avvia. Se continua ad andare in crash, la terza email è l'ultima finché non ha funzionato per 15 minuti.

Se chiudi LoudStream di persona, si chiude anche il guardiano, e restano chiusi entrambi finché non riapri LoudStream o non rifai il login. Dopo un aggiornamento apri LoudStream una volta: monitoraggio e guardiano ripartono solo allora. Per un PC che deve ripartire da solo dopo un blackout, attiva anche l'accesso automatico di Windows, preferibilmente con un utente senza diritti di amministratore. Non è coinvolto alcun servizio esterno.

### Senza finestra

`LoudStreamHeadless` (`LoudStreamHeadless.exe` su Windows) monitora e invia email senza finestra e senza Qt. Usa le impostazioni e i preset della finestra. Se non è già attivo lo avvia la finestra. Per tenerlo attivo senza finestra attiva **Options → Go on without a window**, oppure avvialo direttamente; i passaggi sono nella [guida](docs/GUIDE_ita.md#5-senza-finestra).

Le finestre si collegano a lui e si possono aprire, chiudere o andare in crash senza interrompere il monitoraggio. Stream e opzioni cambiati in una finestra compaiono in tutte le altre. Possono collegarsi solo i programmi dello stesso utente sullo stesso PC.

| Situazione | Cosa ricevi |
| :--- | :--- |
| Problema che dura 30 s senza interruzioni | Un'email "down" con il motivo |
| Stream che va e viene | Un'email "unstable" alla terza caduta |
| Audio regolare per 30 s dopo uno dei due casi | Un'email "recovered" con la durata |
| Ancora fermo dopo il tempo di ripetizione (60 min) | Un promemoria |
| Un canale stereo muto per 60 s mentre l'altro suona | Un'email "channel silent", e una quando entrambi sono tornati da 30 s |
| Brevi interruzioni | Nulla; vengono scritte nel log |

È un problema: stream disconnesso, connesso ma senza dati audio per 10 s, oppure sotto la soglia di silenzio (-45 LUFS) per 10 s. Le pause più brevi e i singoli click non contano. I 30 secondi partono dall'inizio del problema e si possono cambiare nelle opzioni.

- Un canale è considerato muto se è almeno 30 dB sotto l'altro. Gli stream mono non sono interessati. Se una radio usa di proposito un solo canale, disattiva il controllo nelle opzioni; vale per tutti gli stream.
- Le email restano su disco finché il server di posta non le accetta, vengono ritentate fino a 24 ore e sopravvivono a un riavvio.
- Gli stream che cadono insieme condividono una sola email, se hanno gli stessi destinatari.
- Se non sono raggiungibili né gli stream né il server di posta, è offline il PC di monitoraggio. Le radio non vengono incolpate: i destinatari globali ricevono una sola email quando la connessione torna.
- Se il server di posta è nella rete locale, risponde anche senza internet. In quel caso vale lo stesso se spariscono insieme, senza alcuna risposta, stream di almeno due server esterni. I destinatari globali vengono avvisati subito, e le radio ancora ferme dopo il ritorno ricevono il loro avviso. Senza destinatari globali viene avvisata direttamente ogni radio.
- Un'interruzione più breve del limite non viene segnalata, anche se è finita tra due tentativi di connessione.
- I server vengono trattati con riguardo. Uno stream rifiutato (accesso errato, non trovato) viene ritentato spesso all'inizio, poi al massimo ogni 5 minuti; una richiesta `Retry-After` viene rispettata fino a 5 minuti. Uno stream corretto può quindi essere notato dopo 5 minuti.
- LoudStream si identifica come `LoudStream/<versione>`, così una radio può escluderlo dai dati di ascolto. Ogni stream usa una connessione da ascoltatore e tutto il suo bitrate.
- Il certificato di uno stream HTTPS deve essere valido: se è scaduto, autofirmato o di un altro sito, lo stream risulta "disconnected", con il motivo. Una CA privata va installata nel sistema. Per HLS questo vale per la playlist, non per i segmenti audio.
- Con il disco pieno gli allarmi continuano dalla memoria e la finestra mostra un avviso.
- Più istanze di LoudStream dello stesso utente non inviano due volte lo stesso allarme.
- Se le email non partono, la finestra lo segnala in rosso.
- Se va in crash il programma di monitoraggio, una finestra aperta lo riavvia in pochi secondi con gli stessi stream. Nel frattempo nessuno stream appare verde.
- Se dentro LoudStream muore o si blocca la ricezione di uno stream o l'invio delle email, viene sostituita solo quella parte. Gli stream sono ricevuti in processi separati, fino a 32 in ciascuno; se uno va in crash viene sostituito e la finestra continua. Se l'archivio degli allarmi non risponde più, la finestra lo segnala e il guardiano, se attivo, riavvia LoudStream.

Scegli i valori adatti al tuo programma: 30 secondi di musica molto piano vengono segnalati come silenzio, e uno stream che alterna 40 s fermo e 40 s attivo invia un'email ogni volta.

---

## Architettura

```text
stream_worker -> analyzer -> alerts -> notifier -> SMTP
                                 \        |
                                  \     store (SQLite)
                                   v
              monitor (li unisce tutti, thread proprio)
                                   |
              service (in LoudStreamHeadless.py)
                                   |  connessione locale
            finestre (LoudStream.py, PyQt6), quante ne vuoi
```

`receivers` esegue la ricezione in processi figli, così vengono usati tutti i core del processore. Il nucleo di monitoraggio in `src/loudstream_core/` non dipende dalla finestra. Gli allarmi funzionano anche se la finestra è occupata o ridotta a icona, e ogni modulo ha i propri test.

## Precisione misurata

`tests/test_analyzer.py` confronta lo strumento con un calcolo indipendente basato sui coefficienti pubblicati in ITU-R BS.1770. La tolleranza è ±0,1 LU, come in EBU Tech 3341.

| Segnale (stereo, 48 kHz) | Riferimento ITU | LoudStream | Differenza |
| :--- | :---: | :---: | :---: |
| Seno 1 kHz, -23 dBFS | -22,99 | -23,04 | 0,04 LU |
| Seno 1 kHz, -33 dBFS | -32,99 | -33,04 | 0,04 LU |
| 1 kHz, canali in opposizione di fase, -20 dBFS | -19,99 | -20,04 | 0,04 LU |
| Seno 100 Hz, -20 dBFS | -21,82 | -21,86 | 0,04 LU |
| Seno 10 kHz, -20 dBFS | -16,65 | -16,69 | 0,04 LU |
| Rumore bianco | -19,89 | -19,93 | 0,04 LU |

LoudStream non misura loudness integrato, loudness range o picchi, e non è un misuratore EBU Mode certificato.

```bash
pip install --require-hashes -r requirements.lock
pytest
```

I test provano anche la finestra reale con una radio locale e un server di posta locale.

---

## Struttura del Progetto

```text
LoudStream/
├── AGENTS.md, .agents/skills/    # istruzioni per agenti AI di sviluppo
├── src/
│   ├── LoudStream.py             # una finestra
│   ├── LoudStreamHeadless.py     # inizia qui: il monitoraggio
│   ├── LoudStreamWatchdog.py     # riavvia LoudStream se si ferma
│   ├── loudstream_gui/           # widget PyQt6
│   ├── loudstream_core/          # nucleo di monitoraggio, senza GUI
│   ├── requirements.txt
│   └── customization/            # preset e standard predefiniti: standards.json, Default.csv
├── requirements.lock             # versioni esatte per test e build, Python 3.12
├── tests/
└── Windows/                      # spec PyInstaller, script Inno Setup, ffmpeg_bin/
```

I dati utente (preset, impostazioni, allarmi non inviati, log) sono in `%LOCALAPPDATA%\LoudStream` su Windows e in `~/.config/LoudStream` su Linux. I dati della versione 1.1 vengono copiati lì una sola volta al primo avvio. Se torni a una versione precedente, questa conserva il file delle impostazioni più recente come copia `.bak` prima di salvare il proprio (dalla 1.2 in poi).

---

## Installazione

### Opzione 1: Installer Ufficiale per Windows 10/11

Il modo più rapido e immediato per installare LoudStream su Windows.

1. Scarica l'installer dalle Releases:
[LoudStream_installer.exe](https://github.com/Jasssbo/LoudStream/releases/)

2. Esegui l'installer e completa il wizard di installazione.

3. L'applicazione verrà installata con:
   - `ffplay.exe` integrato (da FFmpeg) e runtime Python con librerie PyQt6, numpy e pyqtgraph per la renderizzazione grafica.
   - Collegamento sul Desktop (opzionale).
   - Collegamento nel Menu Start (opzionale).
   - Disinstallazione automatica tramite `uninstall.exe` nella cartella `C:\Program Files\LoudStream`

> **Nota**: L'installer richiede privilegi di amministratore e sistema operativo Windows 10 o superiore (64-bit).

---

### Opzione 2: Build Manuale da Sorgenti

#### Prerequisiti

- Python 3.12 o superiore
- FFmpeg (scaricabile da [ffmpeg.org](https://ffmpeg.org/download.html) oppure con `sudo apt install ffmpeg` su Linux e `winget install ffmpeg` su Windows)

#### Procedura

##### 1. Clona il repository

```bash
git clone https://github.com/Jasssbo/LoudStream.git
cd LoudStream
```

##### 2. Crea e attiva l'ambiente virtuale

```bash
# Creazione del venv
python -m venv .venv

# Attivazione su Windows PowerShell:
.\.venv\Scripts\Activate.ps1

# Attivazione su Linux/macOS:
source .venv/bin/activate
```

> Per il Prompt dei comandi (CMD) di Windows: `.venv\Scripts\activate.bat`

##### 3. Installa le dipendenze Python

```bash
pip install -r src/requirements.txt
```

##### 4. Installa FFmpeg e i pacchetti di sistema

```powershell
# Su Windows PowerShell
winget install ffmpeg
```

```bash
# Su Linux (Debian/Ubuntu)
sudo apt update && sudo apt install ffmpeg libxcb-cursor0
```

Dipendenze principali contenute in [`src/requirements.txt`](src/requirements.txt):

- `PyQt6` - Framework per l'interfaccia grafica
- `pyqtgraph` - Rendering grafico ad alte prestazioni
- `numpy` - Calcolo vettoriale e ring buffer
- `scipy` - Elaborazione del segnale digitale e filtri IIR di pesatura K
- `pyloudnorm` - Coefficienti di pesatura K di fallback per sample rate diversi da 44,1/48 kHz (e verifiche di riferimento nei test)
- `av` - Binding C di PyAV per demuxing e decodifica tramite FFmpeg
- `keyring` - Custodia della password SMTP (Linux)

---

### Creazione dell'Eseguibile con PyInstaller (Opzionale)

Dalla cartella principale del repository:

```powershell
# Su Windows PowerShell
pip install --require-hashes -r requirements.lock
python Windows/prepare_build.py
pyinstaller --distpath Windows/dist --workpath Windows/build Windows/LoudStream.spec
```

`Windows/prepare_build.py` scarica `ffplay.exe` (build di [gyan.dev](https://www.gyan.dev/ffmpeg/builds/), versione e checksum fissati) e raccoglie le licenze. L'eseguibile compilato verrà salvato in `Windows/dist/LoudStream/LoudStream.exe`.

---

### Creazione dell'Installer con Inno Setup (Opzionale)

1. Installa [Inno Setup](https://jrsoftware.org/isinfo.php).
2. Dopo i passaggi qui sopra, compila con:

```powershell
iscc Windows/installer.iss
```

L'installer autoinstallante verrà generato in `Windows/Output/`.

---

## Requisiti di Sistema

| Requisito | Minimo | Raccomandato |
| :--- | :--- | :--- |
| **Sistema Operativo** | Windows 10 64-bit / Linux x86_64 | Windows 11 / Distribuzione Linux moderna |
| **Python** | 3.12+ (solo build da sorgenti) | 3.12+ |
| **RAM** | 4 GB | 8 GB |
| **Processore** | 2 core | 4 core oltre i 60 stream |
| **Spazio su Disco** | ~200 MB | 500 MB |

Misurato con 124 stream MP3 locali da 128 kbps su un processore per notebook del 2012 (Intel i5-3210M, 2 core, Linux): circa 1,3 dei suoi 4 thread e 0,9 GB senza finestra, un po' più memoria e circa 0,1 thread con la panoramica, 1,8 thread e 1,1 GB con i misuratori, tutto in tempo reale. HTTPS, AAC e bitrate più alti richiedono di più. La rete deve reggere il bitrate di tutti gli stream: 124 × 128 kbps sono 16 Mbit/s senza interruzione.

---

## Licenza

Questo progetto è distribuito con licenza **GNU General Public License v3.0 (GPLv3)**. Consulta il file [LICENSE](LICENSE) per tutti i dettagli.  
Software libero: puoi redistribuirlo e/o modificarlo secondo i termini della GNU General Public License pubblicata dalla Free Software Foundation.

L'installer Windows contiene anche `ffplay` (GPLv3), Python, Qt e altre librerie. Licenze e sorgenti sono elencati nella cartella `licenses` del programma installato.

---

## Autore

**Andrea Mazzurana** - [GitHub](https://github.com/Jasssbo)
