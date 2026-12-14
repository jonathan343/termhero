# Changelog

## v0.7.1

### Enhancements
* When star power is ready, the highway shows ENTER · STAR POWER for two seconds, so the key is shown where you're looking.

### Bug fixes
* The first time you finish a song, the results screen celebrates it: it said NEW BEST, but played no fireworks or fanfare.
* Closing the terminal window during a song no longer leaves the song playing in the background.

## v0.7.0

### Features
* Preview songs on the song list: resting on a song plays 20 seconds of it from its preview_start_time (or 30% in), looping until you move on. Press m to turn previews off or on.
* Pause automatically when you switch to another window mid-song, on macOS and Linux in terminals that report focus (Ghostty, kitty, iTerm2, WezTerm, GNOME Terminal).

### Enhancements
* The song preview plays on in the track picker until the song starts.
* Song previews go quiet while termhero's window is in the background, or after 90 seconds without a key.
* Song previews start at a notes.chart's PreviewStart when song.ini doesn't give a preview start.

## v0.6.0

### Features
* Add personal bests: termhero remembers your best score, accuracy and streak on every song and difficulty, celebrates a new best and a flawless run on the results screen, and shows your bests in the song list and track picker.
* Pause a song with Esc (or p or q): resume after a three-beat count-in, restart, or end the song from the pause menu.

### Enhancements
* Show the length of the built-in songs and the demo in the song list, next to their tag.

## v0.5.1

### Enhancements
* When no sound device can be opened, such as on a cloud VM or over a remote session, say so and suggest --null-audio, which plays silently. It used to show miniaudio's "failed to init device".

## v0.5.0

### Features
* Add star power: hit every note in a marked phrase to charge the meter, then press Enter to double your multiplier, up to ×8. Songs whose charts don't mark star power get phrases generated.
* Add Windows support. termhero runs in Windows Terminal and the classic console on Windows 10 or newer, and held notes work in every Windows terminal because the console reports key releases.

## v0.4.0

### Enhancements
* Calm the play screen: the HUD now shows the score, accuracy, streak and an early/late marker. Offset and speed appear briefly when you change them, and pressing I during a song shows timing, input and audio details. The song list drops its settings line and only warns about tap-only input when it applies.

### Bug fixes
* Show the song's full length in the track picker, matching the play screen. It used to stop at the last note, leaving out any outro. Songs with missing or unreadable audio now report it as soon as they're picked.

## v0.3.0

### Features
* Add songs to your library with termhero add, from .sng files, .zip archives (including packs of many songs) and song folders. Each song is checked before it's added, and the summary explains any that were skipped.
* Add songs from the song list: drop a .sng file, .zip archive or song folder onto the terminal, or press A and type a path. Pasted text no longer acts as key presses.

## v0.2.0

### Enhancements
* Give every screen a new look: plum-black backgrounds that read the same in light and dark terminal themes, a block-letter logo, a numbered song list, a big score, a streak meter and a regrouped HUD. Gameplay and controls are unchanged.

### Bug fixes
* Fit the HUD's audio line in an 80-column terminal, and end any HUD value that doesn't fit with an ellipsis.

## v0.1.0

### Features
* Play guitar songs in the terminal on a five-lane highway with the A S D F G keys and space for open notes. Held notes use key releases through the kitty keyboard protocol, with a tap-only fallback for other terminals.
* Include three songs by Sectoid (War of Freedom, Escape from Chaosland and Metal Madness), each charted from Easy to Expert.
* Play Clone Hero songs from folders and .sng packages, with .chart and .mid charts for Guitar, Bass, Rhythm, Guitar Co-op and Keys, and original Frets on Fire songs. Clone Hero libraries in the usual locations are found automatically.
* Keep notes in sync with an audio-driven song clock, calibrate the audio offset from your own timing with the c key, and mute the guitar when you miss.
* Save the audio offset, note speed and last instrument and difficulty between runs.
