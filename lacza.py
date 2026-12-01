"""Kierunek łącza według ról TX i RX z firmware."""
PAIRS = ((0, 1), (0, 2), (1, 0), (2, 0), (1, 2), (2, 1))
ROLES = ("HOST", "NODE_1", "NODE_2")
NAMES = tuple(f"{ROLES[tx]}→{ROLES[rx]}" for tx, rx in PAIRS)
MAC = tuple(f"24:6f:28:aa:bb:{i+1:02x}" for i in range(len(PAIRS)))
ROUND_US = 45_000
SLOT_US = 15_000
