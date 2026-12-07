# Waltz: your own ad-free Spotify

Your **iPhone** just runs the app: it says what song it wants, then saves and plays it.
Your **PC** does the work: it searches YouTube Music, downloads with yt-dlp, and sends the song back.
**Tailscale Funnel** connects them, so it works on Wi-Fi or mobile data, anywhere.

## Set up the PC (one time)
1. Unzip this folder somewhere permanent, e.g. `Documents\Waltz`.
2. Double-click **`start.bat`** and wait. It installs everything by itself (Python, Tailscale, yt-dlp).
   If Windows asks "Do you want to allow this app…", click **Yes**.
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
1. Open that **https://** address in **Safari**. Wi-Fi or mobile data both work.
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
  Move the mouse to turn them back on. (PC case lights: use their own app's "off with display" setting.)
- **Make it yours:** ⚙ → **Appearance** has accent colors, backgrounds, and Classic or Modern headings.
- With an empty library, **Play something for me** and **Autoplay** keep similar songs coming.
- **Song radio** and **Made for you** on Home use YouTube Music's recommendations.
- The full player shows a frame from the song's official music video behind it.
- **⚙ on Home** shows storage, downloads everything, has optional auto-cleanup, and removes downloads.
- **Fast starts:** a song plays as soon as the first bit arrives, never after a full download (saving to the
  phone, when on, happens in the background). The PC also keeps the first ~30 seconds of the songs you're likely
  to tap (search results, Home, recently played, the playlist you opened), so those start instantly.
- **Still slow?** `data\tunes.log` (Waltz Control → 3) shows how long each song took to find and start.
- Audio is **Opus High** (~3 MB per song). If your iPhone can't play Opus, Waltz switches to AAC by itself.

## What's this song?
On the Search page, tap **Listen** and hold your phone near music that's playing. In about 5 to 10 seconds Waltz tells you what it is, and you can play it, add it to a playlist or download it. The sound only goes to your PC, which asks Shazam's song recognition (through the free, unofficial `shazamio` library) what it is. Nothing is recorded or kept.

## Beat effects and falling notes

In the full player the artwork pulses and hits with the music (turn it off in Settings under
**Beat effects**).

For **classical music**, the keyboard button at the top of the player shows the piece's notes falling
onto a piano, or as sheet music. Other songs don't have the button. A song counts as classical when
its title, artist or album names a classical composer, or a catalogue number such as BWV 846,
K. 545 or Op. 27 No. 2.

As soon as a classical piece plays, your PC:

1. reads the notes from the recording (Spotify's Basic Pitch model, Apache-2.0, see `models/`), the
   start of the piece first;
2. looks the piece up in the [Mutopia Project](https://www.mutopiaproject.org), a free library of
   public-domain and Creative Commons sheet music (its catalogue is in `classical/`), downloads the
   score once and lines it up with the recording, following the performer's speeding up and slowing
   down. A score that doesn't really match the recording is not used.

The label above the notes says which you see: **Score from Mutopia**, **From your score**, or **Notes
your PC heard**. The PC also works on the next song in your queue ahead of time.

In classical pieces, impact frames come only on the aggressive moments: chords the score marks
**ff** or **fff** (never mf or softer) that are also played loud in the recording. Without a
score's loudness marks, the loudest chords that jump out of what comes before them count instead.

### Use your own score

If Mutopia doesn't have the piece (or you'd like a different edition), download its score as a
**MIDI** file, for example from MuseScore (Download → MIDI), open the notes screen, tap **Score…**
and pick the file. If MuseScore is installed on the PC, its own files and MusicXML work too.

To refresh the Mutopia catalogue: `python tools/mutopia_index.py path/to/MutopiaProject` (a checkout
of github.com/MutopiaProject/MutopiaProject).

## Updates happen by themselves
Waltz's newest version lives at github.com/JustAnAverageUserFromGitty/waltz.
- **The PC** checks every 2 minutes. When there's a new version it copies in the changed files and restarts, waiting until nobody has played music for 3 minutes. Your `data` folder and password are never touched. Each update is listed in the log (Waltz Control → 3).
- **The iPhone** switches to the new version by itself the next time nothing is playing, and keeps your song, position and queue.
- **To update right away:** open Waltz Control, type **U** and press Enter. It says which version you have and what's new.
- The version number is shown in Waltz Control, in Settings → Your PC, and in the log.
- To stop automatic updates, delete `service\update_from.txt`.

## Good to know
- **To add new songs, the PC must be on.** It won't fall asleep while Waltz runs. Downloaded songs work even with the PC off.
- **If songs stop playing:** open **Waltz Control** and press **1** (restart and update).
- **Forgot your password?** It's in `PASSWORD.txt`, or open **Waltz Control**. **Want a new one?** Run `reset_password.bat`. All devices get logged out.
- **Turn off background mode:** right-click `service\uninstall.ps1` → **Run with PowerShell**. (Running `start.bat` again turns it back on.)
- **MP3 copies for other apps:** run `export_mp3.bat`. It needs ffmpeg once: `winget install Gyan.FFmpeg`.
- **Everything syncs** between your iPhone and the PC window: likes, playlists, renames, reordering and play counts.
  Changes show up on the other device within a few seconds, and edits made on both at once are merged, not overwritten.
  Changes made with no connection are sent when you're back online. (Downloads and Appearance stay per device.)
- Your library is saved on the PC in `data\library.json`, with the last 80 versions in `data\libhist`.
- Keep your password private, and turn on two-factor login for the account you use with Tailscale.
