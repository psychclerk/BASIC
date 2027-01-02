# PyBASIC icon set (`gui.toolbar_icon(name)`)

Toolbar icons come from **wx built-in stock bitmaps** (`wx.ArtProvider`) —
no image files needed; `gui.py` maps each icon name to a stock-art id (with
fallback ids for older wx builds). Use them in a declarative toolbar
(`ICON = "name"`) or imperatively
(`tb.toolbar_add_button("Save", do_save, gui.toolbar_icon("save"))`).

`wrap` (and any unknown name) has no stock bitmap and uses gui.py's
programmatically drawn glyph instead — a mid-blue stroke that stays visible
on both dark and light toolbars. The drawn glyphs are also the fallback when
`wx.ArtProvider` is unavailable.

## Full catalog

| Name | Glyph | Typical use |
|------|-------|-------------|
| `new` | document with lines | New file / create |
| `open` | yellow folder | Open file |
| `save` | blue floppy disk | Save |
| `find` | magnifying glass | Find / search |
| `goto` | arrow to the right | Go to line / jump |
| `refresh` | circular arrows | Refresh / rescan / reload |
| `check` | green checkmark | Check syntax / accept |
| `run` | green play triangle | Run / start |
| `stop` | red square | Stop |
| `help` | blue circle with white `?` | Help |
| `undo` | counterclockwise arrow | Undo |
| `redo` | clockwise arrow | Redo |
| `back` | left-pointing triangle | Navigate back |
| `forward` | right-pointing triangle | Navigate forward |
| `home` | house | Contents / start page |
| `plus` | cross | Add / zoom in |
| `minus` | horizontal line | Remove / zoom out |
| `info` | blue circle with white `i` | Information |
| `warning` | yellow triangle with `!` | Warning |
| `error` | red circle with white X | Error |
| `print` | sheet on a printer tray | Print |
| `copy` | two overlapping rectangles | Copy |
| `cut` | scissors | Cut |
| `paste` | clipboard | Paste |
| `up` | arrow up | Move up / scroll up |
| `down` | arrow down | Move down / scroll down |
| `left` | arrow left | Move left |
| `right` | arrow right | Move right |
| `exit` | door with arrow | Quit / exit |
| `wrap` | two lines joined by an arc | Toggle word wrap |

## Aliases

| Alias | Resolves to |
|-------|-------------|
| `rescan` | `refresh` |
| `search` | `find` |
| `contents` | `home` |

## Usage

```basic
CREATE TOOLBAR tb
    CREATE BUTTON tb_new
        TEXT = "New"
        ICON = "new"
        ON CLICK DO
            do_new()
        END ON
    END CREATE
    CREATE BUTTON tb_save
        TEXT = "Save"
        ICON = "save"
        ON CLICK DO
            do_save()
        END ON
    END CREATE
    CREATE SEPARATOR tb_sep
    END CREATE
END CREATE
```

See `examples/icons.txt` for a runnable gallery that displays every icon.
