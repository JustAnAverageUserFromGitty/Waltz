# Waltz: your own ad-free Spotify

Your **iPhone** just runs the app: it says what song it wants, then saves and plays it.
Your **PC** does the work: it searches YouTube Music, downloads with yt-dlp, and sends the song back.
**Tailscale Funnel** connects them, so it works on Wi-Fi or mobile data, anywhere.

![How Waltz works: your iPhone asks your PC for a song through Tailscale Funnel; the PC gets it from YouTube Music and sends it back](docs/how-it-works.svg)

## Start here: never heard of Waltz? This is for you

**You need:** a Windows PC that stays on (or a Mac), and an iPhone. It's free. It takes about 10 minutes, and most of
that is waiting.

[![Download Waltz for Windows](docs/download-windows.svg)](https://github.com/JustAnAverageUserFromGitty/Waltz/releases/latest/download/Install-Waltz.bat)

1. **On your PC:** click the button above, then open the file you downloaded (**Install-Waltz.bat**).
   - Blue box saying *"Windows protected your PC"*? Click **More info**, then **Run anyway**.
   - Asked *"Do you want to allow this app to make changes?"* Click **Yes**.
2. **Wait** while a black window sets everything up. Twice it needs you:
   - **Sign in to Tailscale** (free): hold **Ctrl** and click the link it shows, then sign in with Google, Microsoft
     or Apple. Tailscale is what lets your iPhone reach your PC from anywhere.
   - If a second link appears, Ctrl+click it and click **Enable**.
3. **On your iPhone:** when it's done, your PC shows a **QR code**. Open the iPhone's **Camera**, point it at the
   code and tap the link. Log in with the **password** the black window shows. Then tap **Share → Add to Home
   Screen**. That's it: open Waltz from its new icon.

Lost the QR code? Open **Waltz Control** (on your desktop) and type **P**. On a Mac, see **Mac** just below: it opens the QR code too.
More detail, with pictures, is right below.

## Download (free, open source)

**Windows:** download **[Install Waltz.bat](https://github.com/JustAnAverageUserFromGitty/Waltz/releases/latest/download/Install-Waltz.bat)** and double-click it. That's the whole install:
one window downloads Waltz into `C:\Users\<you>\Tunes` and sets up everything it needs (Python, yt-dlp,
Tailscale, a password, running in the background). No zip to unpack, nothing else to download.
(If that link doesn't work yet: open **`Install Waltz.bat`** in the file list at the top of this page and
click the **download** button, "Download raw file", on the right.)

- Windows may say **"Windows protected your PC"** because the file isn't from a big company:
  click **More info → Run anyway**. (You can open the file in Notepad first and read every line.)
- If Windows asks **"Do you want to allow this app to make changes?"**, click **Yes**.
- Two things only you can do, the first time, because they're your own accounts: **sign in to
  Tailscale** (a link opens, use Google, Microsoft or Apple) and **turn on Funnel** (click **Enable** if a
  second link appears). Tailscale is free and gives *your* PC its own private web address.
- At the end the window shows your **address** and **password**. Open the address on your iPhone.

![Install on Windows in 4 steps: download and double-click Install Waltz.bat; if Windows warns you, click More info then Run anyway; sign in to Tailscale and click Enable; note the address and password the window shows](docs/install-windows.svg)

**Mac:** open Terminal and paste:

```bash
curl -fsSL https://raw.githubusercontent.com/JustAnAverageUserFromGitty/Waltz/main/install.sh | bash
```

Already have the folder (from GitHub's **Code → Download ZIP**)? Double-click `start.bat` in it instead.

**Docker (Linux server, NAS, Raspberry Pi 64-bit…):** save
[docker-compose.yml](docker-compose.yml) and run:

```bash
docker compose up -d
docker compose logs waltz | grep -i password
```

Then open `http://<that machine>:8765`. Everything Waltz keeps is in the `waltz-data` volume.
- The image is `ghcr.io/justanaverageuserfromgitty/waltz:latest`, built from this repository on every change
  (or build it yourself: `docker build -t waltz .`). Update with `docker compose pull && docker compose up -d`.
- Settings (environment): `WALTZ_PASSWORD` (your own password; otherwise one is made up and printed once),
  `TZ` (your time zone), `CACHE_GB` (how much music to keep, default 0.3), `PORT` (default 8765).
- **iPhone:** to install the app to the Home Screen and listen away from home, the phone needs an **https**
  address. Easiest: Tailscale on that machine and `tailscale funnel --bg 8765`. Any reverse proxy with
  HTTPS (Caddy, Nginx Proxy Manager, Traefik) works too.
- yt-dlp updates itself each time the container starts (and Waltz restarts every night at 4).
  The PO token helper sets itself up inside the container on first start (about a minute).
- Not in Docker: Discord status, turning the PC's screen off, and shutting the PC down from the phone.

### Open source, nothing hidden
- Licensed **MIT** (see `LICENSE`): use it, read it, change it, share it.
- Everything Waltz runs is plain text in its folder: `server.py` (the PC side), `static/index.html` (the
  app), and the `.bat`/`.ps1` scripts. No accounts, no ads, no tracking, no analytics.
- Your music, library, password and settings stay on **your** PC, in `Tunes\data`. Nothing is sent to
  the people who made Waltz. The only places Waltz talks to: YouTube and YouTube Music (songs, search,
  covers), Wikipedia (fun facts), LRCLIB (lyrics), Mutopia (classical sheet music), Shazam (only when you use
  "What's this song?": a few seconds of what the mic hears), GitHub (updates, shared fun facts), PyPI
  (Python packages, when it updates), Tailscale (your address), and Discord on your own PC if you turn it on.
- **Updates** come from this GitHub repository by themselves, so everyone gets new versions and the shared
  fun facts (`facts.json`). Want to stay on your own copy? Delete `service\update_from.txt`.
- Thanks: the ideas for artist pages, playlist import and controlling one device from another came from
  looking at [Butler](https://github.com/DGuckert/Butler) (MIT), another self-hosted music app. Waltz's
  versions are written from scratch.
- Be fair: Waltz downloads from YouTube for your own listening. That's against YouTube's terms, so keep
  it personal: don't sell it, don't host it for strangers, and don't share the song files.

## Set up the PC (one time)
1. Use the installer above. (Or unzip the folder somewhere permanent, outside OneDrive, and double-click **`start.bat`**.)
2. It installs everything by itself (Python, Tailscale, yt-dlp). If Windows asks "Do you want to allow this app…", click **Yes**.
3. Only two things need you, and only the first time:
   - **Sign in to Tailscale:** Ctrl+click the link it shows and sign in with Google, Microsoft or Apple.
   - **Enable Funnel:** if another link appears, Ctrl+click it and click **Enable**.
4. Windows asks **"Do you want to allow this app to make changes?"** Click **Yes**.
   This sets Waltz up to run quietly in the background.
5. Done. The window shows your **address** and **password** (also saved in `PASSWORD.txt`). You can close it.

### Waltz now runs in the background
- No window to keep open. Waltz starts when the PC turns on, even before you log in.
- If it ever crashes, it restarts by itself within a few seconds.
- Every night at 4 AM it restarts and updates yt-dlp.

### Two icons (Desktop and Start menu)
- **Waltz** opens the music player on this PC, in its own window. Log in once with your password.
  Keys: **Space** play/pause, **← →** jump 10 seconds, **Ctrl+← →** previous/next song, **/** search.
- **Waltz Control** shows whether Waltz is running, your address and your password. From there:
  **1** restart and update, **2** stop, **3** see the log, **4** open the folder, **5** open the player.

## Put it on your iPhone

![Put it on your iPhone in 3 steps: open your address in Safari, log in with your password, then Share and Add to Home Screen](docs/install-iphone.svg)

1. Scan the **QR code** your PC shows with the iPhone's Camera (or open Waltz Control and type **P** to see it),
   or type that **https://** address into **Safari**. Wi-Fi or mobile data both work.
2. Enter your password (it's in `PASSWORD.txt` on the PC).
3. Tap **Share → Add to Home Screen → Add**, then always open Waltz from that icon.

## Using it
- **Search** finds official songs only (YouTube Music's song catalog), with real album art.
- Songs **stream** from your PC and are **not saved** on your phone, unless you tap **Download** (✓).
  Downloaded songs play with **no internet at all**. Settings has an option to save songs automatically.
- **Smart downloads** (on by default, in ⚙): your 30 most-played songs are kept on the phone by themselves.
- **If your PC is off,** Waltz says so right away and opens your Downloads. It reconnects by itself when the PC is back.
- **Search suggestions** appear as you type. Tap ↖ to add a suggestion to the box and keep typing.
- **Swipe** the mini player left/right to skip, or up to open the player. Swipe the player down to close it,
  or swipe the cover sideways to skip.
- **Reorder** a playlist (or Liked Songs): open it, tap **⇅ Reorder**, drag the **≡** handles, tap **Done**.
- **Bedtime:** turn off the PC's monitors without stopping Waltz: the **Waltz Screen Off** icon on the desktop,
  **6** in Waltz Control, or from your phone (⚙ → **Turn off the PC screen**, or in the sleep-timer ☾ menu).
  Move the mouse to turn them back on.
- **PC lights off:** from your phone, ⏻ (top of Home) → **Turn off the PC lights** turns off the RGB on fans,
  RAM, keyboard, mouse and so on, and leaves the screen and the music alone. **Turn the PC lights back on**
  puts each one back exactly how it was (same colors and effect). It works through **OpenRGB**, a free app
  that knows most brands' lights. Set it up once:
  1. Download OpenRGB from **openrgb.org** and open it. It should list your lights under Devices.
  2. In its **Settings** → **General**: turn on **Start at Login**, **Start Minimized** and **Start Server**.
  3. Close your brand's own lighting app (MSI Center / Mystic Light, iCUE, Armoury Crate, NZXT CAM...) or
     turn its lighting off: two apps controlling the same lights fight over them.
  If Windows Firewall asks about OpenRGB, click **Cancel**: Waltz talks to it on this PC only, so it doesn't
  need the network. Waltz installs what it needs by itself.
- **Make it yours:** ⚙ → **Appearance** has accent colors, backgrounds, and Classic or Modern headings.
- With an empty library, **Play something for me** and **Autoplay** keep similar songs coming.
- **Learns what you like:** the mixes on Home start from 4 songs by different artists you're into, with
  recent plays and likes counting most, and a different 4 each day. Skip a song in its first 30 seconds and
  it counts against it (play it to the end and that's forgiven). Mixes and Autoplay leave out songs you keep
  skipping, a second upload of the same song, and songs you played in the last few hours, and never put the
  same artist twice in a row. **New to you** on Home has only songs you've never played. Autoplay keeps
  going from the last song you didn't skip, so one bad pick doesn't steer the rest.
- **Song radio** and **Made for you** on Home use YouTube Music's recommendations.
- **Artist pages:** tap the artist's name in the player, or ⋯ → **Go to artist** on any song: their picture,
  popular songs (play or shuffle them all), albums, singles, a few lines about them, and similar artists.
  Tap an album to see and play all of it.
- **Import a playlist:** Library → **＋ New playlist** → *Import from YouTube or YouTube Music* (paste the
  playlist's link; it must be public or unlisted), or *Import from Spotify or another app*: Spotify can't
  export playlists itself, so save one as a CSV file with a free tool like Exportify and pick the file, or
  paste a list of songs, one per line (`Artist - Song`). Waltz finds each song on YouTube Music (matching the
  length too, so you get the right version) and lists any it couldn't find.
- **Control one device from another:** when music plays on your iPhone, Home on your Mac (or any other
  device) shows *Playing on iPhone* with ⏮ ⏯ ⏭. Tap the song for more: **Play it here instead** moves the
  song over, from where it is. Commands reach the iPhone within a few seconds while it's playing; an iPhone
  that's paused with Waltz in the background gets them once Waltz is opened again.
- The full player shows a frame from the song's official music video behind it.
- **⚙ on Home** shows storage, downloads everything, has optional auto-cleanup, and removes downloads.
- **Light on data:** the app opens instantly from the copy saved on your phone. In the background it checks the
  PC for a newer one, and if nothing changed the answer is a few bytes. The app (when it did change), your
  library, search results and lyrics travel compressed, about 70% smaller.
- **Fast starts:** a song plays as soon as the first bit arrives, never after a full download (saving to the
  phone, when on, happens in the background). The PC also keeps the first ~30 seconds of the songs you're likely
  to tap (search results, Home, recently played, the playlist you opened), so those start instantly.
- **With a YouTube account signed in** (see "YouTube's bot checks"), the top 3 results of each search are got
  ready right away, so tapping one a few seconds later starts it in about a second.
  YouTube rate-limits an account that looks up too many songs, so songs got ready ahead of time stop at 120 an
  hour (`set WALTZ_BG_PER_HOUR=…` in `service\env.bat`); songs you tap always play. If YouTube limits the
  account anyway, Waltz goes on signed out for an hour and says so in the log.
- **Still slow?** `data\tunes.log` (Waltz Control → 3) shows how long each song took to find and start.
- Audio is **Opus High** (~3 MB per song). If your iPhone can't play Opus, Waltz switches to AAC by itself.

## Made for you

Your Library has playlists that fill and update themselves from what you play and like:
**On Repeat** (what you've played most this month, also on Home), **Most Played**, **Forgotten
Favourites** (songs you loved but haven't played in two months) and **Recently Added**.

## Library backups

Every day your library changes, your PC first saves your liked songs and playlists as they were
(in `data/backups/`). It keeps the last 30 days, then one a month for a year. In **Settings → Library
backups**, pick a day to bring back one playlist, or to put all your liked songs and playlists back
the way they were. Your history stays, and your library as it was just before is saved too, so a
restore can be undone the same way.

## Searching for classical music

Classical searches are tidied up before they go to YouTube Music: short and misspelt names work
("rach", "tchaik", "debusy"), and bare numbers become catalogue numbers ("rach prelude 3 2" searches
for Rachmaninoff Prelude Op. 3 No. 2, "bach bwv846" for BWV 846). The results are then ordered by
how well they fit: the right composer, opus and number first, well-known performers before others,
and arrangements, covers, remixes and "relaxing music for sleep" compilations last (unless you search
for those).

## What's this song?
On the Search page, tap **Listen** and hold your phone near music that's playing. In about 5 to 10 seconds Waltz tells you what it is, and you can play it, add it to a playlist or download it. The sound only goes to your PC, which asks Shazam's song recognition (through the free, unofficial `shazamio` library) what it is. Nothing is recorded or kept.

## Beat effects and sheet music

In the full player the artwork pulses and hits with the music (turn it off in Settings under
**Beat effects**).

For **classical music**, the note button at the top of the player shows the piece's printed sheet
music: the whole score, page after page, to scroll through. Other songs don't have the button. A song
counts as classical when its title, artist or album names a classical composer, or a catalogue number
such as BWV 846, K. 545 or Op. 27 No. 2.

As soon as a classical piece plays, your PC looks it up in the
[Mutopia Project](https://www.mutopiaproject.org), a free library of public-domain and Creative
Commons sheet music (its catalogue is in `classical/`), and downloads the score's PDF once (plus its
MIDI files, to tell which movement is playing). The pages are drawn from the PDF at your phone's
screen size (`sheetpdf.py`). The PC gets the next song in your queue ready ahead of time.

### Piano channels and score videos

When you search for a classical piece, the well-known piano YouTubers' videos of it come first, under
**Piano channels** (Rousseau, Patrik Pietschmann, Tiffany Poon, Valentina Lisitsa, Paul Barton and
others; the list is `PIANO_CHANNELS` in `classical/__init__.py`). Only videos of the very piece you
searched for are shown. Famous pieces can be searched by name alone ("clair de lune", "la campanella",
"fur elise"): Waltz adds the composer.

Next, videos that show the printed score moving along with the
recording come, under **With the sheet music** (from channels such as incipitsify, gerubach and
Score Follower, or videos titled "with score"). Play one and the note button shows the video's picture,
kept in step with the music: the score and the recording always match. The PC downloads just the
picture (720p) once.

If streaming a song breaks off partway (it happens most with long pieces), the phone has the PC
download the whole file and carries on from the same spot, instead of skipping the song. Why it
broke is written in `data\tunes.log`, and the latest lines can be read on the phone in
**Settings › PC log** (with a Copy button). When the PC can't get a song at all, the phone shows why.

Other search results put the official versions first: songs from YouTube Music's catalogue, then
the artists' own uploads (their channel, VEVO, official videos), then everyone else's.

### Use your own sheet music

If Mutopia doesn't have the piece, or you'd like a different edition, tap **Score…** and pick its
**PDF** (for example from IMSLP or MuseScore). MuseScore files and MusicXML work too if MuseScore is
installed on the PC.

To refresh the Mutopia catalogue: `python tools/mutopia_index.py path/to/MutopiaProject` (a checkout
of github.com/MutopiaProject/MutopiaProject).

## Your PC from the phone

The ⏻ button at the top of Home (or Settings > Your PC) can **turn off the PC's screen** (the music keeps
playing), **shut the PC down** (in 1 minute, so you can still cancel it from the same menu), check for
updates, clean up, and show the PC log. Once the PC is off, only songs downloaded to the phone play
until you turn it back on.

## Sounds

Waltz makes small sounds as you use it, in the style of a game console's menus (all made by Waltz itself as
you tap, no sound files and nothing copied from any game): bubbly pops when you tap, a little scale that
climbs when you tap quickly, chip-style blips for tabs, menus, skipping and adding to the queue, a sparkle
when you like a song, ticks while the PC updates, a chime when it's done, a power-down when the PC turns off.
Pages, menus and the player slide with a springy, iOS-like motion, and buttons squish when pressed (less of
it if your phone is set to Reduce Motion).
Settings > Sounds:

- turn sounds on and off, and set how loud they are
- tap ▶ to hear any sound, and switch single sounds off
- tap ⤒ to use **your own sound** for any of them (an mp3, m4a or wav from your phone, a few seconds
  long). It's saved on the PC in `data/sounds` (for example `success.mp3`), so every device plays it.
  ↺ puts the Waltz sound back. You can also copy files into that folder yourself.

On an iPhone, sounds play only while music plays (each sound would otherwise make the Dynamic Island
pop on and off; Settings can change that) and they follow the silent switch.

## Waltz Wrapped

Your year in music, like Spotify Wrapped: tap **Your Waltz Wrapped** on Home (or Settings > Waltz Wrapped).
It shows your minutes listened, first song, top songs and artists, when you listen, your longest streak,
your average tempo and your listening personality, then a summary you can share as a picture.
Switch between this month, this year, earlier years or all time on the first page.
Tap to go forward, tap the left side to go back, hold to pause.

The PC keeps every play in `data/plays.jsonl` (minutes are worked out from the songs' lengths).

## About this song

The player shows each song's **BPM and key** under the seek bar. Tap them, or ⋯ > About this song, for
its tempo, key and vibe, how often you've played it, and a few fun facts from Wikipedia. The PC measures
the tempo and key itself from its copy of the song (both are estimates), and keeps them in
`data/songinfo.json`.

It also gives a **vibe** ("Low cortisol, everything's easy", "Night drive", "Villain era"...). That's
Waltz's own guess from the tempo and key, not something it looked up. Under **Trends online** are the
trends a song was part of (TikTok sounds, memes, viral comebacks), when its Wikipedia article mentions them.

Tap **Edit** on that screen to change any of it: fix the tempo or key when the PC's guess is off, pick
your own vibe, add your own fun facts and trends, or hide a Wikipedia line that's wrong. Your changes are
saved on the PC, so every device sees them, and a new lookup never undoes them. Facts, trends, vibe and
hidden lines belong to the song: every upload of it with the same name and artist shows them
(`data/songnotes.json`). Tempo and key stay with the upload you changed, since a sped-up or live version
has its own (`data/songinfo.json`).

**Fun facts for everyone.** `facts.json` comes with Waltz and its updates, so everyone using your Waltz
gets the facts, trends and vibes in it (matched by the song's name and artist, so any upload of it works).
As the owner, set it up once in Settings > Share your fun facts: make a GitHub key (fine-grained, only this
repository, Contents: Read and write) and paste it there. Your PC then shares by itself, in batches: once
10 songs have changes waiting, or a week after the first one, as one commit (or tap Share now). Songs you
mark **Keep private** in their Edit screen are never shared. facts.json is public, like the rest of the repo.

There are also a few hidden surprises. Have fun finding them.

## Event songs

Some songs bring their own little scene to the player: snow on winter songs, rain on rainy ones, bats
and fog on Halloween songs, hearts on Valentine's songs, balloons on birthday songs, fireworks at New
Year, and disco lights on "September" (with a countdown to the 21st night of September). On the big
day itself there's confetti.

**All I Want for Christmas Is You** is frozen in ice until November. From November 1 the ice cracks
and melts a little more each day (the label counts down to Christmas), and on Christmas Eve it's time.

## Waltz on the PC itself

- **As an app:** in Waltz Control pick **7**. A **Waltz** icon appears on your desktop and in the Start menu. It
  opens Waltz in its own window (no address bar or tabs), with its own taskbar icon; the keyboard's media keys
  and Windows' volume pop-up control it. To pin it, right-click its taskbar icon > Pin to taskbar.
- **In a browser:** open http://127.0.0.1:8765 on the PC (or your Waltz address anywhere else).
- Both are the same Waltz as on the phone: search, library, settings, the version badge, Discord.

## On a Mac

Double-click `start.command` (the first time: right-click > Open). It sets everything up and keeps Waltz running
while its window is open, updates itself like on Windows, and keeps the Mac awake meanwhile. A MacBook should
stay plugged in, with the lid open (or an external screen attached). For Discord, keep the Discord app open on the
Mac. For the app: open Waltz in Safari, then File > Add to Dock.

## Discord

While Discord is open on the PC, your Discord profile shows what you play on Waltz ("Listening to…", with the
cover and time left). It goes away when you pause. Turn it off in Settings → Show on Discord.

## Keep Waltz out of OneDrive

Everything Waltz keeps (your library, playlists, password, the songs it saves, pictures, its log) is
inside its own folder. If that folder is in OneDrive (on the Desktop or in Documents, when OneDrive backs
those up), OneDrive uploads every song Waltz saves. Waltz Control then shows **M  Move Waltz out of
OneDrive**: it moves the whole folder to `C:\Users\<you>\Tunes`, sets Waltz up again from there (the
shortcuts too), and only then removes the old copy (it goes to OneDrive's recycle bin). If anything goes
wrong, nothing is deleted and Waltz starts again where it was.

## Updates happen by themselves
Waltz's newest version lives at github.com/JustAnAverageUserFromGitty/waltz.
- **The PC** checks every 2 minutes. When there's a new version it copies in the changed files and restarts, waiting until nobody has played music for 3 minutes. Your `data` folder and password are never touched. Each update is listed in the log (Waltz Control → 3).
- **The iPhone** switches to the new version by itself the next time nothing is playing, and keeps your song, position and queue.
- **To update right away:** open Waltz Control, type **U** and press Enter. It says which version you have and what's new.
- **From the iPhone:** the badge at the top of Home (next to ⚙) shows the version the PC runs, and turns green with
  **Update** when a newer one is waiting. Tap it to update now: the PC gets the newest version and restarts if
  needed (about 20 seconds), then the app reloads. Settings → Version does the same.
- The version number is shown in Waltz Control, in Settings → Your PC, and in the log.
- To stop automatic updates, delete `service\update_from.txt`.

## Good to know
- **To add new songs, the PC must be on.** It won't fall asleep while Waltz runs. Downloaded songs work even with the PC off.
- **If songs stop playing:** open **Waltz Control** and press **1** (restart and update).
- **YouTube's bot checks:** YouTube sometimes asks Waltz to "confirm you're not a bot". Waltz sets up a free
  helper for this by itself (bgutil, in `data\pot`): it makes the same "proof of origin" (PO token) YouTube's own
  apps send, so YouTube trusts the PC. It needs no account and runs only on the PC (port 4416, not reachable
  from outside). Its progress shows in the PC log (lines starting "PO tokens:"). To turn it off, add
  `set WALTZ_NO_POT=1` to `service\env.bat`.
- **If YouTube still bot-checks the PC** (new songs slow, "not a bot" or "403" in the PC log), sign Waltz into a
  **spare** YouTube account. Never your main one: YouTube can restrict an account used this way.
  1. Make a new Google account. On the PC, open **Firefox** and install the add-on **Get cookies.txt LOCALLY**.
  2. Open a **private window** (Ctrl+Shift+P). Allow the add-on there when Firefox asks: Add-ons → Get cookies.txt
     LOCALLY → **Run in Private Windows: Allow**.
  3. In the private window, go to youtube.com and sign in with the spare account. Then click the add-on's icon →
     **Export** (it saves a file such as `youtube.com_cookies.txt`).
  4. Close the private window right away (so YouTube doesn't change those cookies), and **don't sign out**.
  5. Move the file into Waltz's `data` folder and rename it to **`youtube_cookies.txt`**. No restart needed.
     The PC log says "YouTube account: signed in". To stop, delete the file.
- **Forgot your password?** It's in `PASSWORD.txt`, or open **Waltz Control**. **Want a new one?** Run `reset_password.bat`. All devices get logged out.
- **Turn off background mode:** right-click `service\uninstall.ps1` → **Run with PowerShell**. (Running `start.bat` again turns it back on.)
- **MP3 copies for other apps:** run `export_mp3.bat`. It needs ffmpeg once: `winget install Gyan.FFmpeg`.
- **Everything syncs** between your iPhone and the PC window: likes, playlists, renames, reordering and play counts.
  Changes show up on the other device within a few seconds, and edits made on both at once are merged, not overwritten.
  Changes made with no connection are sent when you're back online. (Downloads and Appearance stay per device.)
- Your library is saved on the PC in `data\library.json`, with the last 80 versions in `data\libhist`.
- **Little space on the PC:** songs are kept on the PC for quicker replays, but never more than 300 MB (about 100
  songs), and none unplayed for 2 days. Album art, lyrics, beats and sheet music go after 14 days unused, and
  pictures never take more than 40 MB (they're saved as WebP, about half the size of JPEG for the same picture). Every 6 hours Waltz also removes what older versions left behind and
  half-finished downloads (and the old log), and says in the log how much it freed. To do it right away, tap
  Settings → Clean up the PC. To change the limits, add e.g.
  `set CACHE_GB=1` (songs), `set WALTZ_IMAGES_MB=20` or `set WALTZ_KEEP_DAYS=30` to `service\env.bat`.
- Keep your password private, and turn on two-factor login for the account you use with Tailscale.
