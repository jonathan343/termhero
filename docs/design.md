# termhero · Night Press

The menus look like a record sleeve with a hand-lettered block logo and a pink spectrum. During play, the same oversized type belongs to the score.

## Palette

Plum black `#100D18` and raised plum `#231D30` carry ivory text `#FAF6ED` and muted lavender `#A99EBC`. Citron `#DAFF54` marks selections and scoring. Lilac `#BFA0FF` and pink `#FF75B4` accent the headings and spectrum. The frets stay green, red, yellow, blue and orange, with purple for open notes. Electric cyan `#70E2FF` belongs to star power alone.

## Screens

- **Song select** keeps the numbered track list and drops the permanent settings line, leaving room for search, import messages and errors. A yellow line appears only in terminals that can't report key releases, warning that held notes finish on their own.
- **Loading** keeps the song and artist still while the current decoding step changes underneath.
- **Track select** highlights the active row, difficulty and note count together. A preview of the five keys introduces the fret colours when space allows.
- **Play** keeps attention on the highway. Each judgment appears once below the frets. The block score, accuracy and streak share the side column with a single mark for average timing. Offset and speed appear briefly when adjusted. Press `i` to keep them visible and inspect recent hits, input and audio diagnostics.
- **Star power** marks phrase notes with a cyan face between lane-coloured caps, so the lane still reads at a glance; a phrase broken by a miss returns to normal colours. The meter sits under the streak, and once it can be used the arrows at the strike line turn cyan and an `ENTER` badge appears beside it. While active, the highway takes a cyan tint, its outer rails light up and the multiplier badge turns cyan. In the compact layout the meter is four cells after the streak count, one per phrase, and `ENTER ✶` replaces the `I details` hint.
- **Results** gives judgment counts, best streak and timing advice room after the song. Sustain totals appear only when there were holds to score, and star power reports phrases completed and how often it was used.
- **Personal bests** stay quiet until there is something to celebrate. A new best puts a citron `NEW BEST` badge beside the score label, with the points gained, and a full combo adds a pink `FULL COMBO` badge: the two moments worth a screenshot. Otherwise the best to beat sits in muted lavender at the top of the side column. A new best accuracy or streak turns that value citron with "new best" beneath it. The song list gives each played song one citron column, its accuracy or `FC`, for the track Enter would pick (named in the header), and on narrow screens that takes the place of the charter. The highlighted song's full best (score, accuracy, streak and track) sits in lilac at the bottom of the list, where the drop hint otherwise goes. The track picker adds a lilac `BEST` row under the note counts with the selected instrument's accuracy, or `FC`, on each difficulty, citron for the selected one, and one citron line with that track's best score and streak. Play itself is unchanged.

At 80×24 the highway and HUD sit side by side. Wider screens give the lanes more space. At 20–23 rows the score fits on one line. Below 78 columns or 20 rows, the HUD and details share the margins above and below the lanes, keeping every note visible down to 40×16.
