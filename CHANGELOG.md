# Changelog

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
