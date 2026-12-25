"""Reference external world for the simulator: IRQ and bus drivers.

Models only what DR-0003/0004 say the outside does, at cycle resolution.
It sees the CPU's pins (ACK, strobe, select) and nothing else.
"""


class Bench:
    """IRQ sources and bus drivers.

    requests -- [(e0, vector), ...]: the controller raises IRQ so that the
        edge closing cycle ``e0`` is the first to sample it, holds it until
        the ACK pin rises, withdraws it, and drives ``vector`` in that ACK
        cycle.
    irq -- optional raw waveform, ``irq(cycle) -> bool``, ORed with the
        requests; it is not affected by ACK.
    vectors -- vectors for ACK cycles that no request accounts for.
    ports -- {port: byte or [bytes, ...]}: the peripheral on that port
        drives in every second cycle it is selected, taking list values in
        order.
    extra -- fault injection: ``extra(cycle) -> {driver: byte}`` added to
        the legitimate drivers.
    """

    def __init__(self, requests=(), irq=None, vectors=(), ports=None, extra=None):
        self.requests = sorted(requests)
        self.irq = irq
        self.vectors = list(vectors)
        self.ports = {
            port: list(v) if isinstance(v, (list, tuple)) else v
            for port, v in (ports or {}).items()
        }
        self.extra = extra
        self.selected = 0  # previous cycle's select vector
        self.count = 0  # consecutive cycles it has been selected

    def drive(self, cycle, ack, strobe, select):
        drivers = {}

        self.count = self.count + 1 if select and select == self.selected else 1
        self.selected = select
        if select and self.count % 2 == 0:
            port = select.bit_length() - 1
            value = self.ports.get(port)
            if isinstance(value, list):
                value = value.pop(0) if value else None
            if value is not None:
                drivers[f"port{port}"] = value

        if ack:
            if self.requests and self.requests[0][0] <= cycle:
                drivers["irqc"] = self.requests.pop(0)[1]
            elif self.vectors:
                drivers["irqc"] = self.vectors.pop(0)

        level = bool(self.requests and self.requests[0][0] <= cycle)
        if self.irq is not None:
            level = level or bool(self.irq(cycle))

        if self.extra is not None:
            for name, value in self.extra(cycle).items():
                # A duplicate name is a second driver, not a replacement.
                drivers[name if name not in drivers else name + "'"] = value
        return level, drivers
