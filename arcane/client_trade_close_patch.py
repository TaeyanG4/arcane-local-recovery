"""Version 1.0.0: connect native purchase/sale X buttons to server close.

Original 426ee0 identifies the scrollbar X as button 2, but 42e880's
button table has no action for BUY(14) or SELL(18). Preserve the native
hit test and all other controls. Send the same 0226 Close as the visible
NPC menu; the server owns restoration, window closing and quote invalidation.
"""
from arcane import client_shop_patch as shop

SITE = 0x42e880
ORIGINAL = bytes.fromhex('56 8b f1 6a 01')


def emit_trade_close(a):
    a.label('trade_close')
    a.emit('83 7c 24 08 02'); a.branch('0f 85', 'trade_original')
    a.emit('83 7c 24 04 0e'); a.branch('0f 84', 'trade_check')
    a.emit('83 7c 24 04 12'); a.branch('0f 85', 'trade_original')
    a.label('trade_check')
    a.emit('9c 60 3b 0d 84 cc 58 00')
    a.branch('0f 85', 'trade_ignore')
    a.branch('e8', shop.shop_code()[1]['live'])
    a.emit('85 c0'); a.branch('0f 84', 'trade_ignore')
    a.emit('83 7c 24 28 0e'); a.branch('0f 85', 'trade_sale')
    shop._state(a, 'a1', shop.PHASE)
    a.emit('48 83 f8 01'); a.branch('0f 87', 'trade_ignore')
    a.emit('8b 81 8c 11 00 00'); a.branch('e9', 'trade_visible')
    a.label('trade_sale')
    shop._state(a, 'a1', shop.PHASE)
    a.emit('83 e8 0a 83 f8 01'); a.branch('0f 87', 'trade_ignore')
    a.emit('8b 81 9c 11 00 00')
    a.label('trade_visible')
    a.emit('85 c0'); a.branch('0f 84', 'trade_ignore')
    a.emit('83 38 01'); a.branch('0f 85', 'trade_ignore')
    # CP949 CArchive: DWORD 0226, BYTE flag0, CString "닫기" (4 bytes).
    a.emit('83 ec 0c c7 04 24 26 02 00 00 c7 44 24 04 00 04 b4 dd')
    a.emit('66 c7 44 24 08 b1 e2 89 e0 6a 01 6a 0a 50 b9 88 cc 58 00')
    a.branch('e8', 0x432900)
    a.emit('83 c4 0c')
    a.label('trade_ignore')
    a.emit('61 9d 31 c0 c2 08 00')
    a.label('trade_original')
    a.data.extend(ORIGINAL)
    a.branch('e9', SITE + len(ORIGINAL))
