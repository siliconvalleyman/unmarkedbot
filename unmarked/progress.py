from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TransferProgress:
    percent: int | None = None
    bytes_per_second: int | None = None
    preparing: bool = False

    def changed_since(self, previous: "TransferProgress | None", step: int) -> bool:
        if previous is None:
            return True
        if self.preparing or previous.preparing:
            return self.preparing != previous.preparing
        if self.percent != previous.percent:
            if self.percent is None or previous.percent is None or self.percent == 100:
                return True
            if self.percent < previous.percent or self.percent - previous.percent >= step:
                return True
        if self.bytes_per_second is None or previous.bytes_per_second is None:
            return self.bytes_per_second != previous.bytes_per_second
        return abs(self.bytes_per_second - previous.bytes_per_second) >= max(
            10_000, previous.bytes_per_second // 4
        )

    def encode(self) -> str:
        if self.preparing:
            return "-1"
        return f"{self.percent if self.percent is not None else '-'} {self.bytes_per_second or '-'}"

    @classmethod
    def decode(cls, data: bytes) -> "TransferProgress":
        parts = data.split()
        if parts == [b"-1"]:
            return cls(preparing=True)
        if len(parts) not in (1, 2):
            raise ValueError("invalid progress sample")
        percent = None if parts[0] == b"-" else int(parts[0])
        speed = int(parts[1]) if len(parts) == 2 and parts[1] != b"-" else None
        if (percent is not None and not 0 <= percent <= 100) or (speed is not None and speed <= 0):
            raise ValueError("invalid progress sample")
        return cls(percent, speed)
