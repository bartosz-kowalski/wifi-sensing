# Quick log check script

times = {}

for line in open("monitor.log"):
    if not line.startswith("CSI_DATA"):
        continue
    parts = line.split(",", 9)
    round_nr = int(parts[1])
    time_us = int(parts[2])
    tx = int(parts[3])
    rx = int(parts[4])
    times[(round_nr, tx, rx)] = time_us

max_diff = {1}

for (round_nr, tx, rx), host_time in sorted(times.items()):
    # Host's timestamp of a node broadcast vs. the other node's timestamp
    if rx != 0 or tx == 0:
        continue
    other_node = 3 - tx                  # 1 -> 2, 2 -> 1
    key = (round_nr, tx, other_node)
    if key in times:
        diff_ms = (host_time - times[key]) / 1000
        print("round", round_nr, "NODE_" + str(tx), "difference:", diff_ms, "ms")
