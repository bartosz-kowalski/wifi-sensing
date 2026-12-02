"""Kierunek łącza według ról TX i RX z firmware."""
PAIRS = ((0, 1), (0, 2), (1, 0), (2, 0), (1, 2), (2, 1))
ROLES = ("HOST", "NODE_1", "NODE_2")
NAMES = tuple(f"{ROLES[tx]}→{ROLES[rx]}" for tx, rx in PAIRS)

# Muszą zgadzać się z SENSE_SLOT_MS w firmware/main/main_config.h
SLOT_US = 20_000
ROUND_US = 3 * SLOT_US
