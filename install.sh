#!/bin/sh
# Add DT Tool to the application menu and ~/.local/bin for the current user.
# The program keeps running from this folder. Undo with: ./install.sh --remove
set -eu

here=$(dirname "$(readlink -f "$0")")
data=${XDG_DATA_HOME:-$HOME/.local/share}
command=$HOME/.local/bin/dt-tool
desktop=$data/applications/local.DtTool.desktop
icon=$data/icons/hicolor/scalable/apps/local.DtTool.svg

if [ "${1:-}" = --remove ]; then
    [ ! -L "$command" ] || rm -f "$command"
    rm -f "$desktop" "$icon"
    echo "Removed the menu entry and command."
    exit 0
fi

if [ -e "$command" ] && [ ! -L "$command" ]; then
    echo "$command already exists and is not a link; leaving everything as is." >&2
    exit 1
fi

mkdir -p "$(dirname "$command")" "$(dirname "$desktop")" "$(dirname "$icon")"
ln -sfn "$here/dt-tool" "$command"
cp "$here/dttool/data/icons/hicolor/scalable/apps/local.DtTool.svg" "$icon"
cat > "$desktop" <<EOF
[Desktop Entry]
Type=Application
Name=DT Tool
Comment=View, edit and compare device tree sources
Exec="$here/dt-tool" %F
Icon=local.DtTool
Terminal=false
Categories=Development;
Keywords=dts;dtsi;device tree;overlay;
EOF
echo "Installed. Start it from the application menu or with: dt-tool"
