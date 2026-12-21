import os, sys, urllib.error
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from connect_assignments import prepare_transfer, receive_transfer
from ditable import Ditable
EXPECTED={"Управления","Сотрудники","Поручения","Отчёты","Общие поручения"}
EXPECTED_NAME="Контроль поручений — СГСН ЯНАО — групповые поручения"
def main():
    mode=os.environ.pop("CHECK_MODE","")
    envelope=os.environ.pop("CHECK_ENVELOPE","")
    if mode=="assignments_key" and not envelope:
        prepare_transfer()
        return
    if mode!="assignments_check" or not envelope:
        raise ValueError()
    client=Ditable(receive_transfer(envelope))
    access=client.authenticate()
    data=client.base_request("GET","/metadata/")["metadata"]
    tables={t["name"]:t for t in data["tables"]}
    title=access.get("dtable_name") or data.get("dtable_name") or data.get("name")
    print("New base name matches: " + ("yes" if title==EXPECTED_NAME else "not supplied" if not title else "no"))
    print("Known tables present: " + str(len(EXPECTED & tables.keys()))+"/5")
    print("Total tables: " + str(len(tables)))
    print("Read-write permission: " + ("yes" if access.get("permission") in {"rw","write","read-write"} else "no" if access.get("permission") in {"r","read","read-only"} else "unconfirmed"))
    task=tables.get("Поручения",{})
    group=tables.get("Общие поручения",{})
    left=next((x for x in task.get("columns",[]) if x.get("name")=="Общее поручение" and x.get("type")=="link"),None)
    right=next((x for x in group.get("columns",[]) if x.get("name")=="Исполнения" and x.get("type")=="link"),None)
    a,b=((x or {}).get("data") or {} for x in (left,right))
    valid=bool(a.get("link_id") and a.get("link_id")==b.get("link_id") and a.get("other_table_id")==group.get("_id") and b.get("other_table_id")==task.get("_id") and a.get("is_multiple") is False and b.get("is_multiple") is True)
    print("Grouped assignment relationship correct: "+("yes" if valid else "no"))
try:
    main()
except urllib.error.HTTPError as error:
    print("DiTable HTTP status: "+str(error.code))
    raise SystemExit(1) from None
except Exception as error:
    print("Diagnostic stopped: "+type(error).__name__)
    raise SystemExit(1) from None
