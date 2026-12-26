"""How well does Apple's image classifier tell food from everything else?"""
import collections, io, json, os, random, statistics, time
import pyarrow.parquet as pq
from PIL import Image
import objc, Vision
from Foundation import NSURL

def note(title, text):
    print(title, text, flush=True)
    print(f"::notice title={title}::" + text.replace("%", "%25").replace("\n", "%0A"), flush=True)

def classify(path):
    with objc.autorelease_pool():
        h = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(path), {})
        r = Vision.VNClassifyImageRequest.alloc().init()
        ok, err = h.performRequests_error_([r], None)
        if not ok:
            raise RuntimeError(str(err))
        return {str(o.identifier()): float(o.confidence()) for o in r.results()}

R = random.Random(1)
os.makedirs("f", exist_ok=True)
rows = pq.read_table("food.parquet").to_pylist()
R.shuffle(rows)
food = []
for i, r in enumerate(rows[:250]):
    im = Image.open(io.BytesIO(r["image"]["bytes"])).convert("RGB"); im.thumbnail((360, 360)); p = f"f/{i}.jpg"; im.save(p); food.append(p)
a = json.load(open("annotations/instances_val2017.json"))
cat = {c["id"]: c for c in a["categories"]}
has = collections.defaultdict(set)
for x in a["annotations"]:
    has[x["image_id"]].add(cat[x["category_id"]]["name"])
FOOD = {c["name"] for c in cat.values() if c["supercategory"] == "food"}
TABLE = {c["name"] for c in cat.values() if c["supercategory"] == "kitchen"} | {"dining table"}
def pick(test, n):
    ids = [i["id"] for i in a["images"] if test(has[i["id"]])]; R.shuffle(ids); return [f"val2017/{i:012d}.jpg" for i in ids[:n]]
plain = pick(lambda s: not s & (FOOD | TABLE), 350)
table = pick(lambda s: not s & FOOD and s & TABLE, 150)
sets = {"food101": food, "no food": plain, "table or cup, no food": table}
out, t = {}, time.time()
first = classify(food[0])
note("labels", f"{len(first)} in all; top of a dish: {sorted(first.items(), key=lambda x: -x[1])[:12]}")
foody = [k for k in first if any(w in k for w in ("food", "drink", "bever", "meal", "dish", "dessert", "restaurant", "table", "plate", "bowl", "cook", "cup"))]
note("food-like names", ", ".join(sorted(foody)))
json.dump(sorted(first), open("labels.json", "w"))
note("all names", " ".join(sorted(first)))
for name, paths in sets.items():
    t = time.time(); out[name] = [classify(p) for p in paths]
    note(f"speed {name}", f"{len(paths)} photos, {(time.time()-t)/len(paths)*1000:.0f} ms each")
for label in ("food", "drink", "tableware", "restaurant", "utensil", "plate", "bowl"):
    lines = []
    for name, res in out.items():
        v = [r.get(label, 0) for r in res]
        lines.append(f"{name}: " + "  ".join(f">{c}: {sum(x > c for x in v)/len(v):.1%}" for c in (.1, .2, .3, .4, .5, .6, .7, .8, .9)))
    note(f"share above: {label}", "\n".join(lines))
for name in ("no food", "table or cup, no food"):
    worst = sorted(zip(out[name], sets[name]), key=lambda x: -x[0].get("food", 0))[:12]
    note(f"surest wrong: {name}", "\n".join(f"{p[-16:]} food={r['food']:.2f} " + ",".join(k for k, _ in sorted(r.items(), key=lambda x: -x[1])[:6]) + f" | coco: {','.join(sorted(has[int(p[-16:-4])]))}" for r, p in worst))
miss = sorted(zip(out["food101"], food), key=lambda x: x[0].get("food", 0))[:12]
note("least sure of real food", "\n".join(f"{p} food={r['food']:.2f} " + ",".join(k for k, _ in sorted(r.items(), key=lambda x: -x[1])[:6]) for r, p in miss))

# The tool's own check, on the same pictures, four at a time.
from beli_tool.food import SURE, FoodCheck
t = time.time(); check = FoodCheck(lambda p: p)
kept = {name: sum(v >= SURE for v in check.scores(paths).values()) / len(paths) for name, paths in sets.items()}
note("the tool", f"at {SURE}: " + ", ".join(f"{k} {v:.1%}" for k, v in kept.items()) + f"; {(time.time()-t)/sum(map(len, sets.values()))*1000:.0f} ms each")
