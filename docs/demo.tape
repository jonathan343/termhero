# Records docs/demo.gif, the gameplay GIF in the README.
#
#   vhs docs/demo.tape
#
# Run it from the repository root with VHS (https://github.com/charmbracelet/vhs)
# installed. The song plays through your speakers while it records. 80x24 is the
# default terminal size, and the size the HUD is laid out for.

Output docs/demo.gif

Set Shell zsh
Set Theme "Catppuccin Mocha"
Set FontSize 16
Set Columns 80
Set Rows 24
Set Padding 16
Set WindowBar Colorful
Set Framerate 30

# Start with fresh settings so the song list and HUD look the same for everyone.
Hide
Type "clear && TERMHERO_HOME=$(mktemp -d) uv run -q termhero --autoplay"
Enter
Wait+Screen /War of Freedom/
Show

# The song list, then the track picker, then the song.
Sleep 2s
Enter
Sleep 1.5s
Enter
Sleep 16s

Hide
Ctrl+C
