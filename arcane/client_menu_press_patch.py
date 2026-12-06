"""Version 1.0.0: bind native menu release to the preceding mouse press.

Fragments live in the existing VIT code/data pages. The main-window hook
observes normalized messages, including presses outside the field. The field
release hook retains native capture/cursor cleanup, but never selects a row
that appeared after the press. No timer, server delay or game value is used.
"""
MAIN_SITE = 0x4C1690
MAIN_ORIGINAL = bytes.fromhex('53 8b 5c 24 08')
UP_SITE = 0x4BCDE0
UP_ORIGINAL = bytes.fromhex('8b 81 a8 3f 00 00')
STATE_SIZE = 32
VALID, PLAYER, ID, WORLD, FIELD, NPC, MODE, KEY = range(0, STATE_SIZE, 4)


def emit_menu_press(a, state_va):
    def absolute(op, address):
        a.emit(op); a.word(address)

    def saved(op, offset):
        absolute(op, state_va + offset)

    def clear():
        saved('c7 05', VALID); a.word(0)

    a.label('menu_message')
    a.emit('81 7c 24 04 01 02 00 00')
    a.branch('0f 85', 'menu_maybe_up')
    a.emit('9c 60'); clear()
    # ESI/EBP are signed field-local x/y. ECX is the main window object.
    a.emit('0f bf 74 24 30 0f bf 6c 24 32 2b a9 bc 00 00 00')
    a.emit('81 fe 20 03 00 00'); a.branch('0f 83', 'menu_down_done')
    a.emit('81 fd a0 01 00 00'); a.branch('0f 83', 'menu_down_done')
    absolute('83 3d', 0x5834B4); a.emit('00'); a.branch('0f 85', 'menu_down_done')
    absolute('8b 3d', 0x58CCC4); a.emit('85 ff'); a.branch('0f 84', 'menu_down_done')
    a.emit('ff 77 1c ff 15 54 e5 50 00 85 c0'); a.branch('0f 84', 'menu_down_done')
    absolute('8b 1d', 0x58CCC0); a.emit('85 db'); a.branch('0f 84', 'menu_down_done')
    a.emit('8b 43 48'); absolute('3b 05', 0x533510); a.branch('0f 85', 'menu_down_done')
    absolute('a1', 0x5832F8); a.emit('48 83 f8 3f'); a.branch('0f 87', 'menu_down_done')
    # Native UI controls have precedence over field menus.
    absolute('8b 0d', 0x5847FC); a.emit('85 c9'); a.branch('0f 84', 'menu_down_done')
    a.emit('55 56'); a.branch('e8', 0x49DD10)
    a.emit('85 c0'); a.branch('0f 85', 'menu_down_done')
    a.emit('31 c0 83 bb a8 3f 00 00 00'); a.branch('0f 84', 'menu_down_context')
    a.emit('8b 83 b0 3c 00 00')
    a.label('menu_down_context'); saved('a3', NPC)
    absolute('8b 15', 0x5847D0); saved('89 15', MODE)
    a.emit('09 d0'); a.branch('0f 84', 'menu_down_done')
    a.emit('55 56 53 b9 38 31 58 00'); a.branch('e8', 0x48BEF0)
    a.emit('83 f8 ff'); a.branch('0f 84', 'menu_down_done')
    saved('a3', KEY); saved('89 1d', PLAYER); saved('89 3d', FIELD)
    a.emit('8b 43 48'); saved('a3', ID)
    absolute('a1', 0x58CCE4); saved('a3', WORLD)
    saved('c7 05', VALID); a.word(1)
    a.label('menu_down_done'); a.emit('61 9d'); a.branch('e9', 'menu_original')

    a.label('menu_maybe_up')
    a.emit('81 7c 24 04 02 02 00 00'); a.branch('0f 85', 'menu_original')
    # Even an UP consumed by a main-window control invalidates this press.
    a.emit('ff 74 24 0c ff 74 24 0c ff 74 24 0c')
    a.branch('e8', 'menu_original'); clear(); a.emit('c2 0c 00')
    a.label('menu_original'); a.data.extend(MAIN_ORIGINAL)
    a.branch('e9', MAIN_SITE + len(MAIN_ORIGINAL))

    a.label('menu_release')
    a.emit('9c 60')
    # Original UP has already cleared held-left and released capture.
    a.emit('83 b9 a8 3f 00 00 00'); a.branch('0f 85', 'menu_check_press')
    absolute('83 3d', 0x5847D0); a.emit('00'); a.branch('0f 84', 'menu_release_pass')
    a.label('menu_check_press')
    saved('83 3d', VALID); a.emit('01'); a.branch('0f 85', 'menu_release_skip')
    saved('39 0d', PLAYER); a.branch('0f 85', 'menu_release_skip')
    saved('39 35', FIELD); a.branch('0f 85', 'menu_release_skip')
    a.emit('8b 41 48'); saved('3b 05', ID); a.branch('0f 85', 'menu_release_skip')
    absolute('a1', 0x58CCE4); saved('3b 05', WORLD); a.branch('0f 85', 'menu_release_skip')
    absolute('a1', 0x5847D0); saved('3b 05', MODE); a.branch('0f 85', 'menu_release_skip')
    a.emit('31 c0 83 b9 a8 3f 00 00 00'); a.branch('0f 84', 'menu_up_context')
    a.emit('8b 81 b0 3c 00 00')
    a.label('menu_up_context'); saved('3b 05', NPC); a.branch('0f 85', 'menu_release_skip')
    a.emit('57 53 51 b9 38 31 58 00'); a.branch('e8', 0x48BEF0)
    a.emit('83 f8 ff'); a.branch('0f 84', 'menu_release_skip')
    saved('3b 05', KEY); a.branch('0f 85', 'menu_release_skip')
    a.label('menu_release_pass'); clear(); a.emit('61 9d')
    a.data.extend(UP_ORIGINAL); a.branch('e9', UP_SITE + len(UP_ORIGINAL))
    a.label('menu_release_skip'); clear(); a.emit('61 9d'); a.branch('e9', 0x4BCF49)


def sites():
    return [(MAIN_SITE, MAIN_ORIGINAL, 'menu_message'),
            (UP_SITE, UP_ORIGINAL, 'menu_release')]
