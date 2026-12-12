# Records docs/demo.gif, the gameplay GIF in the README.
#
#   vhs docs/demo.tape
#
# Run it from the repository root with VHS (https://github.com/charmbracelet/vhs)
# installed. The song plays through your speakers while it records. 80x24 is the
# default terminal size, and the size the HUD is laid out for.

Output docs/demo.gif

Set Shell zsh
# Catppuccin Mocha, with the background set to the game's own plum so the window
# border blends in.
Set Theme { "name": "termhero", "background": "#100D18", "foreground": "#CDD6F4", "selection": "#585B70", "cursor": "#F5E0DC", "black": "#45475A", "red": "#F38BA8", "green": "#A6E3A1", "yellow": "#F9E2AF", "blue": "#89B4FA", "purple": "#F5C2E7", "cyan": "#94E2D5", "white": "#BAC2DE", "brightBlack": "#585B70", "brightRed": "#F38BA8", "brightGreen": "#A6E3A1", "brightYellow": "#F9E2AF", "brightBlue": "#89B4FA", "brightPurple": "#F5C2E7", "brightCyan": "#94E2D5", "brightWhite": "#A6ADC8" }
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
# The first star power phrase, then a jump to the second one, which fills the
# meter to half. Autoplay presses Enter and star power runs for 16 beats.
Sleep 8s
Hide
Sleep 12s
Show
Sleep 11.5s

Hide
Ctrl+C
