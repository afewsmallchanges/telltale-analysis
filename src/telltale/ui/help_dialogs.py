# src/telltale/ui/help_dialogs.py
# Help menu: keyboard shortcuts, the tutorial, and About.
#
# Shortcuts lists only keys (and key + mouse combinations), in tabs. How
# things work (tools, timer modes, boards, sync…) is in the tutorial, also
# in tabs. Both scroll when a page is longer than the window.

from __future__ import annotations

import re
import sys
from html import escape
from importlib import metadata

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
)

from . import theme

# (tab, [(what it does, keys)]). In keys, [X] is drawn as a key cap.
SHORTCUTS = [
    ("Playback", [
        ("Play / pause", "[Space]"),
        ("Back / forward 1 frame", "[←] / [→], or [,] / [.], or scroll"),
        ("Back / forward 10 frames", "[Shift+←] / [Shift+→], or [Shift]+scroll"),
        ("Go to the start / end", "[Home] / [End]"),
        ("Loop on / off", "[L]"),
        ("Loop starts at this frame", "[I]"),
        ("Loop ends at this frame", "[O]"),
        ("Timer zero at this frame", "[T]"),
    ]),
    ("Split view", [
        ("1, 2, 3 or 4 views", "[Ctrl+Shift+1] … [Ctrl+Shift+4]"),
        ("Nudge the selected clip's sync 1 frame", "[Alt+←] / [Alt+→]"),
        ("Nudge it 10 frames", "[Alt+Shift+←] / [Alt+Shift+→]"),
    ]),
    ("Drawing", [
        ("Undo", "[Ctrl+Z]"),
        ("Redo", "[Ctrl+Shift+Z] or [Ctrl+Y]"),
        ("Delete the selected drawing", "[Delete] or [Backspace]"),
        ("Deselect it, or put the tool down", "[Esc]"),
        ("Circle instead of an ellipse", "hold [Shift] while drawing"),
    ]),
    ("Library", [
        ("Open the selected scene or clip", "[Enter], or double-click"),
        ("New project", "[Ctrl+N]"),
        ("New scene in this project", "[Ctrl+Shift+N]"),
        ("Import clips", "[Ctrl+I]"),
        ("Add videos without importing them", "[Ctrl+Shift+I]"),
        ("Import boards", "[Ctrl+B]"),
        ("Tags and details of the selected clips", "[Ctrl+T], also in the player"),
        ("Open a clip and play it", "[Ctrl+O]"),
        ("Rename", "[F2]"),
        ("Delete / remove the selection", "[Delete]"),
        ("Select all", "[Ctrl+A]"),
    ]),
    ("Window", [
        ("Show the library", "[Ctrl+1]"),
        ("Show the player", "[Ctrl+2]"),
        ("Full screen", "[F11], or [F] in the player"),
        ("Leave full screen", "[Esc]"),
        ("Settings", "[Ctrl+,]"),
        ("These shortcuts", "[F1]"),
        ("Quit", "[Ctrl+Q]"),
    ]),
]

# (tab, HTML). Written for someone new to the app; no shortcuts needed to follow it.
TUTORIAL = [
    ("Getting started", """
<h3>Clips, projects and scenes</h3>
<p>A <b>clip</b> is a video you've imported. Importing prepares every frame for
instant stepping backwards and forwards, so it takes a little while and uses disk
space; the original video isn't changed.</p>
<p>A <b>project</b> groups the clips from one session or event. Inside it, a
<b>scene</b> shows up to four clips (or boards) side by side, with their sync,
zoom and drawings saved as you go.</p>
<h3>First steps</h3>
<ol>
<li>Drag videos onto the window, or click the <b>+</b> tile in <b>Clips</b>.</li>
<li>Right-click a clip → <b>Start a new project</b>, or make a project and add clips to it.</li>
<li>In the project's <b>Scenes</b> tab, click the <b>+</b> tile for a new scene,
then double-click a scene to open it in the player.</li>
</ol>
<p>Everything is saved automatically. <b>Quick view</b> (opening a clip without a
project) isn't saved, but <b>Save as project…</b> in the Scenes panel keeps it.</p>
"""),
    ("Player", """
<h3>Moving through the video</h3>
<ul>
<li>Drag the purple <b>main timeline</b>, turn the <b>jog wheel</b>, or scroll over
the picture to step frame by frame.</li>
<li>The play controls sit under the tools: start, back one frame, play / pause,
forward one frame, and <b>loop</b>.</li>
<li>Change the playback speed with the box next to the timeline.</li>
</ul>
<h3>Views</h3>
<ul>
<li>An empty view shows a <b>+</b>: click it to add a clip or board.</li>
<li>The <b>✕</b> at a view's top left empties it; on an empty view it closes the view.</li>
<li>Right-click a view to replace or remove what's in it.</li>
<li>Click a view to select it (it gets a coloured outline).</li>
</ul>
<h3>Zooming in</h3>
<p>Click the <b>crop</b> button at the top left of a view, then drag a box over the
part you want to see. Click it again to show the whole picture.</p>
<p>Settings → Player can show the time and frame number next to the timeline.</p>
<h3>Sound</h3>
<p>Each clip has its own <b>speaker</b> button, next to the crop button: click it to
mute or unmute the clip, and hover over it for its volume. Both are saved with the
scene. Sound plays at 1× speed only.</p>
<h3>Scenes panel</h3>
<p>The scenes of the project are listed on the right: click one to switch to it, or
the <b>+</b> tile at the end for a new one. Drag a scene to change the order, or
right-click it to move, rename or delete it. You can drag scenes in the project's
<b>Scenes</b> tab too.</p>
"""),
    ("Drawing", """
<h3>Tools</h3>
<p>Click a tool to pick it up, and click it again to put it down. With a tool picked
up, drag on the picture to draw: straight line, straight arrow, bendy arrow (follows
every bend of your path), ellipse, or freehand pen.</p>
<h3>Quick or Hold</h3>
<ul>
<li><b>Quick</b> drawings are temporary: they disappear when the frame changes.</li>
<li><b>Hold</b> drawings are saved with the scene and pinned to their frame. They
show for a short time around it (set in Settings → Drawing).</li>
</ul>
<p>On a board, everything stays until you clear it.</p>
<h3>Eraser</h3>
<p>Drag it over pen drawings to rub them out. Other drawings aren't affected.</p>
<ul>
<li><b>Line</b> removes the whole of any pen line it touches.</li>
<li><b>Exact</b> removes only what it passes over. Zoom in (crop) for finer work.</li>
</ul>
<h3>Laser pointer</h3>
<p>For pointing something out without drawing on the video. It's never saved, and it
works while the video plays. Hold the mouse button down over the picture:</p>
<ul>
<li><b>Dot</b> shows a dot until you let go.</li>
<li><b>Draw</b> leaves a trail that fades out when you let go (set how fast in Settings →
Drawing). Press again before it's gone to bring it back and add to it.</li>
</ul>
<h3>Changing drawings</h3>
<ul>
<li>With no tool picked up, click a drawing to select it, then drag to move it.</li>
<li>Pick a colour or <b>Solid / Dashed</b> while it's selected to restyle it.</li>
<li>Right-click it → <b>Delete drawing</b>.</li>
<li><b>Clear Drawings</b> (top middle of the selected view) removes what's on screen
in that view; <b>Edit → Clear All</b> removes every drawing in the scene.</li>
<li>The undo and redo buttons under the colours undo any of these changes.</li>
</ul>
"""),
    ("Split view & sync", """
<h3>Layouts</h3>
<p>Click the <b>split</b> button at the top right of the video area and pick rows ×
columns, for up to four views.</p>
<h3>Syncing clips</h3>
<p>All clips move together on the main timeline. Each clip also has its own coloured
bar under its view: drag it to move just that clip, lining up the same moment in
every view (for example, the start gun). Scrolling over a clip's bar nudges it frame
by frame.</p>
<p>The sync is saved with the scene. Clips with different frame rates stay in step,
because they're synced by time, not by frame number.</p>
"""),
    ("Timer & loop", """
<h3>Timer</h3>
<p>Click <b>Timer</b> in the tools and pick a mode. Its zero is the frame you're on;
drag the orange flag on the main timeline to move it.</p>
<ul>
<li><b>DN</b> counts down to the zero frame.</li>
<li><b>UP</b> counts up from the zero frame.</li>
<li><b>D/U</b> counts down to the zero frame, then up after it.</li>
</ul>
<p>The timer can also be shown on the video (Timer menu → Show timer on the video).</p>
<h3>Loop</h3>
<p>Click the <b>loop</b> button in the play controls to loop playback. The first time,
it loops everything; drag the teal tabs on the main timeline to choose the stretch.
Press and hold (or right-click) the loop button to set the start or end at the
current frame, loop everything, or clear the loop.</p>
<p>Playing from outside the loop starts at its start. Turning looping off keeps its
start and end for next time.</p>
"""),
    ("Boards", """
<h3>Pictures and diagrams</h3>
<p>Boards are pictures — a course map, a start-line plan, a rules diagram — that you
can put in a scene next to your clips and draw on.</p>
<ul>
<li>Import them from <b>Boards</b> (under Clips) with the <b>+</b> tile, or drag
picture files onto the window. PNG, JPEG, BMP, WebP, TIFF, GIF and SVG work.</li>
<li>To put one in a view, click the view's <b>+</b> and choose the <b>Boards</b> tab.</li>
<li><b>Blank</b>, first in that tab, is an empty board that fills its view: white in the light
colour scheme, black in the dark one. It changes with the scheme, or keeps the colour
it was added in (Settings → Appearance).</li>
<li>Right-click a board in Boards to rename or delete it. Deleting it removes it from
every scene that uses it.</li>
</ul>
"""),
    ("Finding clips", """
<h3>Tags and details</h3>
<p>Describe your clips once and you can find them again without watching them. Select
one or more, then <b>Edit → Tags and details…</b> (or right-click; it works on a view
in the player too).</p>
<ul>
<li><b>Tags</b> are words or phrases: tacking, bottom mark, upwind hiking.</li>
<li><b>Details</b> have a value, such as a wind strength of 15 kts. Set up your own in
Settings → Library: each is a speed, distance, temperature or any text.</li>
</ul>
<h3>Searching</h3>
<p>The search box looks at names, tags and details together, and finds clips that match
everything you type:</p>
<ul>
<li><b>tacking 15kts</b> — tagged “tacking”, with a speed of 15 kts</li>
<li><b>tacking 12-18kts</b>, <b>&gt;15kts</b> or <b>&lt;10kts</b> — a range</li>
</ul>
<p>Other units of the same kind are compared too, so 28km/h finds 15 kts.</p>
<h3>Library and Clips</h3>
<p><b>Library</b> lists every video, including ones you've only added. <b>Clips</b> lists
those imported for frame stepping.
Adding a video takes up no space, so you can add a whole day's footage, tag it, and
then import just the clips you need: select them and click <b>Import as clips</b>, or
open one. Tags and details stay with it.</p>
<h3>Sorting</h3>
<p><b>Sort by</b> puts clips in order of file name, date taken, date imported or source
folder. Dates and folders have dividers between them. <b>All</b> is the page's own
order. You can sort in the window for adding a clip to a view or project, too.</p>
"""),
    ("Saving space", """
<h3>Unloading projects</h3>
<p>Imported frames take a lot of disk space. When you don't need a project for a
while, right-click it → <b>Unload</b>: its frames are deleted, but the project, its
scenes, sync, zoom, drawings and thumbnails are all kept.</p>
<p>Right-click → <b>Load</b> (or open one of its scenes) re-imports the frames from
the original videos. If a video has moved, you'll be asked to find it.</p>
<p>Clips shared with another loaded project keep their frames.</p>
"""),
]


def app_version() -> str:
    try:
        return metadata.version("telltale-analysis")
    except metadata.PackageNotFoundError:
        return "development"


# On a Mac, keys are shown the Mac way (Qt already maps Ctrl to ⌘ and Alt to ⌥).
MAC_KEYS = [
    ("[Delete] or [Backspace]", "[⌫]"), ("[Delete]", "[⌫]"),
    ("[F11], or [F] in the player", "[⌃⌘F], or [F] in the player"),
    ("Ctrl+", "⌘"), ("Alt+", "⌥"), ("Shift+", "⇧"), ("[Shift]", "[⇧]"),
]


def _platform_keys(keys: str) -> str:
    if sys.platform == "darwin":
        for pc, mac in MAC_KEYS:
            keys = keys.replace(pc, mac)
    return keys


def _keys_html(keys: str) -> str:
    # "[Ctrl+Z] or [Ctrl+Y]": each [..] as a small grey key cap.
    keys = _platform_keys(keys)
    t = theme.current()
    cap = (f"<span style='background-color:{t.control}; color:{t.text};'>"
           "&nbsp;{}&nbsp;</span>")
    return re.sub(r"\[([^\]]+)\]", lambda m: cap.format(m.group(1)), escape(keys))


def _shortcuts_page(items: list[tuple[str, str]]) -> str:
    rows = "".join(
        f"<tr><td style='padding:4px 24px 4px 0'>{escape(what)}</td>"
        f"<td style='padding:4px 0'>{_keys_html(keys)}</td></tr>"
        for what, keys in items)
    return f"<table cellspacing=0>{rows}</table>"


def _tabbed(parent, title: str, pages: list[tuple[str, str]], note: str = "") -> QDialog:
    # A dialog with one scrolling page per tab.
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(720, 520)
    tabs = QTabWidget()
    for name, html in pages:
        page = QTextBrowser()
        page.setOpenExternalLinks(True)
        page.setHtml(html)
        tabs.addTab(page, name)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    buttons.rejected.connect(dialog.reject)
    layout = QVBoxLayout(dialog)
    layout.addWidget(tabs, 1)
    if note:
        hint = QLabel(note)
        hint.setStyleSheet("color: gray;")
        layout.addWidget(hint)
    layout.addWidget(buttons)
    return dialog


def show_shortcuts(parent=None):
    pages = [(tab, _shortcuts_page(items)) for tab, items in SHORTCUTS]
    _tabbed(parent, "Keyboard shortcuts", pages,
            "How things work — tools, timer, boards, sync — is in Help → Tutorial.").exec()


def show_tutorial(parent=None):
    _tabbed(parent, "Tutorial", TUTORIAL).exec()


def show_about(parent=None, app_title: str = "Telltale Analysis"):
    QMessageBox.about(
        parent,
        f"About {app_title}",
        f"<h3>{app_title}</h3>"
        f"<p>Version {app_version()}</p>"
        "<p>Frame-by-frame video review and analysis for sailing footage.</p>"
        "<p>Free software, licensed under the GNU General Public License v3 or later.</p>"
        "<p>Report issues or suggest new features on the GitHub issues page "
        "<a href='https://github.com/afewsmallchanges/telltale-analysis/issues'>here</a>.</p>",
    )
