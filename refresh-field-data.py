"""Refresh Sprout & Petal's read-only field guide snapshot. Python standard library only."""
import argparse, json, re, urllib.request
from datetime import datetime, timezone
from pathlib import Path

URL = "https://api.miracleparade.com/v1/export"
LOCALES = dict(en="eng", fr="fra", de="deu", ja="jpn", ko="kor", zh="chs", es="spa", pt="por")

def localized(value):
    if isinstance(value, str):
        return {"en": value}
    if not isinstance(value, dict):
        return {}
    return {l: value[k] for l,k in LOCALES.items() if isinstance(value.get(k),str) and value[k].strip()}

def fact(record, key):
    val=record.get(key)
    return val.get("value") if isinstance(val,dict) else val

def extras(record):
    return {e["label"]["eng"]:localized(e.get("value")) for e in record.get("extra",[]) 
            if isinstance(e,dict) and isinstance(e.get("label"),dict) and e["label"].get("eng")}

def en(v):
    return v.get("en","") if isinstance(v,dict) else str(v or "")

def base(row):
    return {"id":row["id"],"name":localized(row.get("name")),"slug":row.get("slug","")}

def price(row,key):
    v=fact(row,key)
    return v if isinstance(v,(int,float)) and not isinstance(v,bool) and v>=0 else None

def build(raw):
    required = ("neighbor","critter","crop","forage","furniture","recipe")
    if not all(isinstance(raw.get(k), list) and raw[k] for k in required):
        raise ValueError("Missing API categories; previous snapshot was not overwritten.")
    all_rows = {r["id"]:r for rows in raw.values() if isinstance(rows,list) for r in rows if isinstance(r,dict) and "id" in r}
    out={"schema":1,"source":"https://miracleparade.com/developers","updated":datetime.now(timezone.utc).date().isoformat()}
    def get_ex(r,keys):
        e=extras(r)
        return {k:e[k] for k in keys if e.get(k)}
    out["creatures"]=[{**base(r),"category":r.get("category",""),"sell":price(r,"sellPrice"),
        "info":get_ex(r,("Distribution","Habitat","Sell price by stars","Shadow size","Catch difficulty","Exhibit")),
        "spawn":[{k:s[k] for k in ("seasons","hours","weather") if s.get(k)} for s in r.get("spawn",[]) if any(s.get(k) for k in ("seasons","hours","weather"))]}
        for r in raw["critter"]]
    out["furniture"]=[{**base(r),"category":r.get("category",""),"buy":price(r,"buyPrice"),"sell":price(r,"sellPrice"),
        "size":fact(r,"size"),"info":get_ex(r,("Type","Quality","Color","Material","Obtained from","Dyeing","Shop price"))}
        for r in raw["furniture"]]
    def refs(r,k):
        return [base(all_rows[x["id"]]) for x in r.get(k,[]) if isinstance(x,dict) and x.get("id") in all_rows]
    out["neighbors"]=[{**base(r),"birthday":fact(r,"birthday"),"loved":refs(r,"lovedGifts"),"disliked":refs(r,"dislikedGifts")}
                      for r in raw["neighbor"] if r.get("role")=="neighbor"]
    # Preserve ingredient requirement text, including alternatives and quality.
    # A pantry entry is one chosen requirement type, not an inferred item grade.
    # Split only clear + and / operators; untranslated/ambiguous strings stay display-only.
    token_names={}
    def canonical(t):
        t=re.sub(r"\s+"," ",t.strip()).casefold()
        return re.sub(r"^vegetable(?=\s*\(|$)","vegetables",t)
    def slots(text):
        return [[t.strip() for t in s.split("/") if t.strip()] for s in text.split("+")]
    out["recipes"]=[]
    for r in raw["recipe"]:
        if r.get("output"):continue
        e=extras(r); ingredients=e.get("Ingredients",{})
        english=en(ingredients)
        rawslots=slots(english) if english else []
        parts=[[canonical(t) for t in slot] for slot in rawslots] if rawslots and all(rawslots) else []
        if parts:
            for i,slot in enumerate(rawslots):
                for j,t in enumerate(slot):
                    token=parts[i][j];token_names.setdefault(token,{"en":t})
            for lang,txt in ingredients.items():
                other=slots(txt)
                if len(other)!=len(parts) or any(len(a)!=len(b) for a,b in zip(other,parts)):continue
                for a,b in zip(other,parts):
                    for t,token in zip(a,b):
                        token_names[token].setdefault(lang,t)
        out["recipes"].append({**base(r),"ingredients":ingredients,"slots":parts,
            "info":get_ex(r,("Quality","Dish type","Cooked in","Base Strength","Effects"))})
    # Proven broader ingredient groups from the API's countsAs classifications.
    # Use a single unit only once; never assume rare/stellar equivalence.
    groups={}
    for kind in ("crop","forage"):
        for r in raw[kind]:
            tags={canonical(t.get("name",{}).get("eng","")) for t in r.get("countsAs",[]) if t.get("name",{}).get("eng")}
            names={canonical(en(localized(r.get("name"))))}
            # The source's Crop field identifies the crop independently of its grade.
            crop=en(extras(r).get("Crop",{}))
            if crop:names.add(canonical(crop))
            for name in names:
                if name and tags:
                    if name in groups:groups[name].intersection_update(tags)
                    else:groups[name]=set(tags)
    # These two categories are explicitly fish, but do not assume every fish counts as seafood.
    for sub in ("freshwater fish","saltwater fish"):
        groups.setdefault(sub,set()).add("fish")
    # Only keep relationships used by the recipe picker.
    out["ingredientTypes"]=[{"id":k,"name":v} for k,v in sorted(token_names.items())]
    out["ingredientGroups"]={k:sorted(v-{k}) for k,v in groups.items() if k in token_names and v-{k}}
    out["crops"]=[]
    for kind in ("crop","forage"):
        for r in raw[kind]:
            e=extras(r);crop=e.get("Crop",{});grade=e.get("Grade",{})
            if not en(crop) or not en(grade):continue
            seed=re.search(r"^([\d,]+)\s+Dough$",en(e.get("Seed price",{})))
            market=re.search(r"^([\d,]+)\s*[-–—]\s*([\d,]+)\s+Dough$",en(e.get("Greenmarket price range",{})))
            out["crops"].append({**base(r),"crop":crop,"grade":grade,"cropKey":en(crop),"gradeKey":en(grade),
                "sell":price(r,"sellPrice"),"seed":int(seed.group(1).replace(",","")) if seed else None,
                "range":[int(x.replace(",","")) for x in market.groups()] if market else None})
    # Refuse partial/broken exports, prevent overwriting the last working file.
    for key,minimum in {"creatures":200,"furniture":500,"neighbors":5,"recipes":80,"crops":40,"ingredientTypes":20}.items():
        if len(out[key])<minimum:raise ValueError(f"Unexpectedly few {key}: {len(out[key])}")
        if any(not row.get("id") or not row.get("name",{}).get("en") for row in out[key]):raise ValueError(f"Invalid {key} record")
        if len({row["id"] for row in out[key]})!=len(out[key]):raise ValueError(f"Duplicate {key} IDs")
    return out

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input",type=Path,help="Use a previously downloaded export instead of the network")
    p.add_argument("--output",type=Path,default=Path(__file__).resolve().parent/"site"/"field-tools-data.json")
    args=p.parse_args()
    if args.input:raw=json.loads(args.input.read_text(encoding="utf-8"))
    else:
        request=urllib.request.Request(URL,headers={"Accept":"application/json","User-Agent":"SproutAndPetal-FieldGuide/1.0"})
        with urllib.request.urlopen(request,timeout=90) as response:
            raw=json.load(response)
    data=build(raw);args.output.parent.mkdir(parents=True,exist_ok=True)
    nextfile=args.output.with_suffix(".tmp")
    nextfile.write_text(json.dumps(data,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
    nextfile.replace(args.output)
    print("Updated",args.output)
    print(", ".join(f"{k}: {len(data[k])}" for k in ("creatures","furniture","neighbors","recipes","crops","ingredientTypes")))
    print("Snapshot date:",data["updated"],"| Bytes:",args.output.stat().st_size)
if __name__=="__main__":main()
