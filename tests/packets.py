"""Synthetic 0x71 stream reports for tests. Offsets follow the README byte map."""


def stream_report(mode=0x26, input_mv=18890, output_mv=18800, battery_mv=16432, output_ma=2400,
                  cells_mv=(4108, 4108, 4109, 4107), charge=100, raw=None):
    """raw: {offset: byte} applied last, for fields the named arguments do not cover."""
    data = bytearray(64)
    data[0] = 0x71
    data[7] = mode
    fields = [(16, input_mv), (18, output_mv), (22, battery_mv), (24, output_ma)]
    for offset, value in fields + list(zip((35, 37, 39, 41), cells_mv)):
        data[offset] = value >> 8
        data[offset + 1] = value & 0xFF
    data[43] = charge
    for offset, value in (raw or {}).items():
        data[offset] = value
    return bytes(data)
