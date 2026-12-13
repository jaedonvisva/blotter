"""The BTC/USD prices the recorder saw during the captured run, merged across agents, for the charts."""
import glob, json, os, sqlite3

demo = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "video", "footage")
run = sorted(glob.glob(os.path.join(demo, "[0-9]*", "")))[-1]
points = []
for path in glob.glob(run + "*.db"):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    for ts, payload in db.execute("select ts, payload from events where type = 'position_snapshot'"):
        h, m, s = ts[11:23].split(":")
        points.append([int(h) * 3600 + int(m) * 60 + float(s), json.loads(payload)["price"]])
    db.close()
with open(os.path.join(demo, "prices.json"), "w") as out:
    json.dump(sorted(points), out)
print(len(points), "prices")
