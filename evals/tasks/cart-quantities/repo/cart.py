"""A shopping cart."""

from dataclasses import dataclass, field


@dataclass
class Cart:
    prices: dict[str, float]
    items: dict[str, int] = field(default_factory=dict)

    def add(self, sku: str, quantity: int = 1) -> None:
        if sku not in self.prices:
            raise KeyError(sku)
        self.items[sku] = quantity

    def total(self) -> float:
        return sum(self.prices[sku] * qty for sku, qty in self.items.items())
