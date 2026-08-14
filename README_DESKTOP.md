# Video-værksted – PySide6-desktopapp

Desktopversionen ligger ved siden af den eksisterende Streamlit-app. Streamlit-filerne er ikke erstattet eller ændret.

## Faner

Appen er samlet i ét vindue med separate arbejdsområder:

- **Klip**: afspil videoen, markér start og slut, og gem uden genkodning
- **Konvertér**: vælg nyt format, codec, opløsning og kvalitetsniveau
- **Saml**: arrangér klip, og vælg tabsfri eller automatisk tilpasset sammenføjning
- **Transskription**: lav lokal tale-til-tekst med Faster-Whisper, ret teksten,
  og eksportér den som tekst eller undertekster
- **Undertekster**: forhåndsvis SRT/VTT, og tilføj teksten som et separat spor
  eller permanent i videobilledet

En video, der allerede er åbnet i Klip-fanen, bliver automatisk gjort klar i
Konvertér-, Transskription- eller Undertekster-fanen, første gang du skifter til den.

## Klip

- Åbn en lokal videofil direkte uden upload eller filstørrelsesgrænse
- Understøttede inputformater: MP4, MOV, MKV, WebM, AVI og M4V
- Drag and drop fra Windows Stifinder
- Afspil, pause og søg med musen på tidslinjen
- Markér start og slut med knapperne eller tastaturgenvejene `I` og `O`
- Klip i en baggrundstråd, så brugerfladen fortsat svarer
- Gem i samme containerformat uden genkodning af video eller lyd

Klipning uden genkodning bevarer codec, opløsning og kvalitet. Startpunktet kan flytte sig en smule til nærmeste keyframe.

## Konvertér

- Outputformater: MP4, MOV, MKV, WebM og AVI
- Videocodecs: H.264, H.265, VP9, AV1 og MPEG-4, afhængigt af det valgte format
- Opløsning: original, 2160p, 1440p, 1080p, 720p eller 480p
- Kvalitet: høj, balanceret eller mindre fil
- Valgfri lyd; AAC bruges i MP4/MOV/MKV, Opus i WebM og MP3 i AVI
- Fremdriftsmåler og mulighed for at annullere
- Send resultatet direkte videre til Klip, Saml, Transskription eller Undertekster

Konverteringen opretter altid en ny fil. Undertekster kopieres ikke i denne første version.

## Saml

- Tilføj flere klip med filvælger eller drag and drop
- Skift rækkefølge ved at trække klippene eller bruge Flyt op/ned
- Åbn det markerede klip direkte i Klip-fanen til afspilning
- Se samlet varighed og tekniske oplysninger for hvert klip
- Automatisk kontrol af container, codec, opløsning, pixelformat, billedrate og lyd
- Tabsfri sammenføjning uden genkodning, når klippene matcher
- Automatisk tilpasning af klip, der har forskellige formater, codecs, opløsninger,
  billedrater eller lydspor
- Output som MP4, MKV eller MOV med H.264-video og AAC-lyd
- Valg af fælles opløsning, billedrate og kvalitet
- Bevar billedformatet med sorte kanter, så billedet ikke beskæres
- Opret et lydspor med stilhed, hvis et inputklip ikke indeholder lyd
- Fremdriftsmåler og mulighed for at annullere
- Automatisk oprydning af de midlertidige, tilpassede klip
- Send resultatet direkte videre til Klip, Konvertér, Transskription eller Undertekster

Ved metoden **Uden kvalitetstab** viser fanen forskellene og deaktiverer Saml-knappen,
hvis klippene ikke matcher. Vælg **Tilpas automatisk** for at normalisere dem og
samle dem alligevel. Undertekster kopieres ikke i denne version.

## Transskription

- Åbn en video eller en lydfil med filvælger eller drag and drop
- Understøttede videoformater: MP4, MOV, MKV, WebM, AVI og M4V
- Understøttede lydformater: MP3, WAV, M4A, AAC, FLAC, OGG, Opus og WMA
- Vælg Tiny, Base, Small, Medium, Turbo eller Large v3
- Dansk er standard; vælg altid videoens faktiske sprog, eller brug automatisk
  registrering, hvis sproget virkelig er ukendt
- Brug automatisk beregning, CPU eller NVIDIA-GPU
- Brug som standard et stærkt filter mod støj og opdigtet tekst
- Frasortér usikre tekstafsnit, og vis antallet efter transskriptionen
- Se tekstafsnit og tidskoder løbende, mens transskriptionen kører
- Afspil video eller lyd direkte ved siden af transskriptionen
- Klik på et tekstafsnit for at hoppe til dets starttid
- Dobbeltklik eller brug **Afspil valgt afsnit** for kun at høre det valgte afsnit
- Følg automatisk det aktuelle tekstafsnit under afspilning
- Ret teksten direkte i tabellen
- Kopiér hele teksten, eller eksportér som TXT, SRT eller VTT
- Send output fra Klip, Konvertér eller Saml direkte til transskription
- Vælg **SRT og åbn i Undertekster** for at fortsætte direkte med den samme video

Første gang en model bruges, bliver den hentet og gemt lokalt i
`%LOCALAPPDATA%\Video-vaerksted\faster-whisper`. Derefter foregår selve
transskriptionen lokalt. **Small** er standardvalget; **Tiny** er hurtigst til en
første prøve. En stor model kræver mere tid, hukommelse og lagerplads.

Hvis resultatet indeholder flydende, men meningsløse sætninger, er det normalt en
Whisper-hallucination fra stilhed, musik, baggrundsstøj eller forkert registreret
sprog. Vælg sproget manuelt og brug Small eller Medium til det endelige resultat.
Det stærke filter er slået til som standard og bør kun slås fra, hvis tydelig, men
meget lav tale bliver fjernet.

## Undertekster

- Åbn MP4, MOV, MKV, WebM, AVI eller M4V sammen med en SRT- eller VTT-fil
- Træk både video og undertekstfil ind fra Windows Stifinder
- Åbn også en video alene, og opret dine egne tekstfelter uden en undertekstfil
- Tryk **Ny tekst** for at oprette et tresekunders tekstfelt ved den aktuelle position
- Vælg før oprettelsen, om teksten skal vises i 3, 5 eller 10 sekunder eller
  gennem hele videoen
- Redigér tekst, starttid og sluttid direkte i tabellen
- Sæt start eller slut præcist ud fra afspillerens aktuelle position
- Træk selve tekstboksen med musen for at placere den præcist i videobilledet
- Træk i boksens røde nederste højre hjørne for at gøre den større eller mindre;
  teksten tilpasser sig automatisk til boksen
- Slet et eller flere valgte tekstfelter
- Se teksten synkroniseret direkte oven på videoen
- Klik på et tekstafsnit for at hoppe til starttiden
- Dobbeltklik eller brug **Afspil valgt afsnit** for kun at afspille afsnittet
- Vælg undertekstsprog og outputformat
- Gem et valgfrit undertekstspor i MKV eller MP4 uden at genkode video og lyd
- Brænd teksten permanent ind i billedet med valg af kvalitet, tekststørrelse og
  placering øverst eller nederst; teksten vises hvid i en massiv sort boks
- Se fremdrift og annullér et igangværende FFmpeg-job
- Send resultatet videre til Klip, Konvertér, Saml eller Transskription

**Valgfrit undertekstspor** bevarer videokvaliteten. MKV anbefales, fordi det kan
rumme flest video- og lydcodecs sammen med et almindeligt SRT-spor. MP4 bruger et
`mov_text`-spor og kan være mindre fleksibelt, hvis inputfilen indeholder codecs,
som MP4 ikke understøtter.

**Brænd ind i billedet** virker i alle almindelige afspillere, men kræver
genkodning af videoen. Output gemmes som H.264-video med AAC-lyd i MP4 eller MKV.
Når **Ny tekst** bruges, vælges denne metode automatisk, så den manuelt skrevne
tekst bliver en permanent del af videobilledet.

## Installation

Kør fra projektmappen:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
```

## Start

Dobbeltklik på:

```text
Start Video-vaerksted.bat
```

Eller start fra PowerShell:

```powershell
.\start_desktop.ps1
```

Eller direkte:

```powershell
.\.venv\Scripts\python.exe desktop_app.py
```

## Tastaturgenveje

- `Ctrl+O`: Åbn video eller lyd i den aktive fane
- `Mellemrum`: Afspil/pause
- `I`: Markér start
- `O`: Markér slut

Den eksisterende webprototype kan stadig startes med:

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```
