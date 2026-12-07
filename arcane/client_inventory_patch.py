"""Version 1.1.0: restore native drag origin after a quantity-dialog pickup.

Original429d10 stores container0/1/2 and slot in UI+f4/f8. Event20's whole
object branch leaves those fields stale. Infer them only from the local
player's bounded, owning item arrays after the original event handler.
This code is emitted into the latest verified runtime's existing code section.
"""

PICKUP_SITE = 0x437AE1
PICKUP_ORIGINAL = bytes.fromhex('e8 aa 14 01 00')


def emit_pickup_context(a):
    a.label('pickup_context')
    # Entered by JMP at the original CALL site; native callee consumes its
    # two existing arguments. Restore all result registers/flags afterwards.
    a.branch('e8', 0x448F90)
    a.emit('9c 60 8b 35 84 cc 58 00 85 f6')
    a.branch('0f 84', 'pickup_done')
    a.emit('8b 3d c0 cc 58 00 85 ff')
    a.branch('0f 84', 'pickup_done')
    a.emit('8b 87 48 00 00 00 3b 05 10 35 53 00')
    a.branch('0f 85', 'pickup_done')
    # A partial pickup owns no container: UI+12f0 retains the real source.
    # Prefer that pointer only while a cursor object exists.
    a.emit('8b 9e e8 12 00 00 85 db')
    a.branch('0f 84', 'pickup_done')
    a.emit('8b 86 f0 12 00 00 85 c0')
    a.branch('0f 84', 'pickup_source_ready')
    a.emit('89 c3')
    a.label('pickup_source_ready')
    for container, owner, array, size in ((0,0x4048,0x40c8,42),
                                         (1,0x4130,0x41b0,18),
                                         (2,0x4218,0x4298,21)):
        a.emit('8d 87'); a.word(owner)
        a.emit('39 83 98 00 00 00')
        a.branch('0f 85', f'pickup_next_{container}')
        a.emit('8b 97'); a.word(array)
        a.emit('85 d2'); a.branch('0f 84', 'pickup_done')
        a.emit('31 c9')
        a.label(f'pickup_scan_{container}')
        a.emit('39 1c 8a'); a.branch('0f 84', f'pickup_found_{container}')
        a.emit(f'41 83 f9 {size:02x}')
        a.branch('0f 82', f'pickup_scan_{container}')
        a.branch('e9', 'pickup_done')
        a.label(f'pickup_found_{container}')
        a.emit('c7 86 f4 00 00 00'); a.word(container)
        a.emit('89 8e f8 00 00 00')
        a.branch('e9', 'pickup_done')
        a.label(f'pickup_next_{container}')
    a.label('pickup_done')
    a.emit('61 9d'); a.branch('e9', PICKUP_SITE + len(PICKUP_ORIGINAL))
