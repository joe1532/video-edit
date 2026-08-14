# Video-værksted

En lokal Streamlit-app, som kan modtage videoer med drag and drop og klippe et markeret tidsinterval uden at genkode videoen.

## Krav

- Python 3.10 eller nyere
- FFmpeg og FFprobe tilgængelige i `PATH`

Kontrollér installationen i PowerShell:

```powershell
python --version
ffmpeg -version
ffprobe -version
```

## Installation

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## Start appen

```powershell
streamlit run app.py
```

Åbn derefter den lokale adresse, som Streamlit viser. Uploadgrænsen er sat til 4 GB i `.streamlit/config.toml`.

## Aktuel funktionalitet

- Drag-and-drop-upload af MP4, MOV, MKV, WebM, AVI og M4V
- Upload af filer på op til 4 GB
- Videoafspiller med musebaseret markering af start og slut
- Klipning uden genkodning, så inputfilens codec, opløsning og kvalitet bevares
- Output i samme containerformat som inputfilen

Klipning uden genkodning følger videoens keyframes, så startpunktet kan flytte sig en smule. Store videoer kræver ekstra RAM og diskplads under behandlingen. Ændring af kvalitet, opskalering og sammenføjning skal tilføjes som separate værktøjer i `video_engine.py`.

## PySide6-appen

Start skrivebordsappen med `Start Video-vaerksted.bat`. Streamlit-versionen ligger fortsat urørt i projektet.

På fanen **Undertekster** er SRT/VTT det almindelige arbejdsforløb. Standardsproget er engelsk, og alle almindelige undertekster følger det fælles valg **Nederst** eller **Øverst**.

En frit placeret tekstboks er et valgfrit supplement:

- Find startpunktet i afspilleren, vælg 3, 5 eller 10 sekunder eller hele videoen, og klik **+ Tilføj egen tekst**.
- Skriv teksten i tabellen. Start- og sluttid kan redigeres eller sættes fra afspillerens aktuelle position.
- Træk tekstboksen med musen for at placere den, og træk i det røde hjørne for at ændre størrelse. Teksten tilpasses automatisk til boksen.
- Vælg individuelt mellem **Hvid tekst på sort boks** og **Sort tekst uden baggrund**. Valget gælder kun egne tekstbokse, ikke importerede SRT/VTT-undertekster.
- Den røde ramme og det røde hjørne er kun hjælpelinjer i forhåndsvisningen og kommer ikke med i den gemte video.
