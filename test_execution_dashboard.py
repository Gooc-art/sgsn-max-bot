import json
import unittest
from datetime import datetime
from unittest.mock import patch
import assignment_reports as ar
import assignments as a
import execution_dashboard as d
import okr_function as f
import hmac
from urllib.parse import urlencode

NOW = 1771409719
KEY = bytes(range(32))
SNAP = {"year": 2026, "updated_at": "2026-12-17T17:00:00+05:00",
        **{key: {"records": []} for key in ("quality","orders","builders")}}


def signed(uid):
    pairs=[("auth_date",str(NOW)),("user",json.dumps({"id":uid}))]
    message="\n".join(f"{key}={value}" for key,value in pairs).encode()
    return urlencode([*pairs,("hash",hmac.digest(KEY,message,"sha256").hex())])


class NewRoute(unittest.TestCase):
    def call(self, view, uid, body=None, policy=None, differs=False):
        board={"type":"execution","checked_at":NOW-int(differs),"updated_at":"2026-12-21T14:00:00+05:00",
               "today":"2026-12-21","units":["1-ТУ","2-ТУ","3-ТУ","4-ТУ"],"tasks":[]}
        remote={f.EXECUTION_POLICY:policy or {"updated_at":NOW,"max_user_ids":["456"]},
             f.EXECUTION_BOARD:board,f.VIEWERS_OBJECT:{"updated_at":NOW,"max_user_ids":["123"]},"okr-snapshot.json":SNAP}
        with patch.dict(f.os.environ,{"SGSN_OKR_MAX_SIGNING_KEY":KEY.hex()}),patch.object(f.time,"time",return_value=NOW),patch.object(f,"read_private_object",side_effect=lambda _,path,limit:json.dumps(remote[path]).encode()) as storage:
            answer=f.handler({"httpMethod":"POST","headers":{"Origin":f.ORIGIN},"body":signed(uid) if body is None else body,
                       "queryStringParameters":{"view":view}},None)
            return answer,[args.args[1] for args in storage.call_args_list]

    def test_manager_only_signed(self):
        for view in ["execution","execution_access"]:
            with self.subTest(view=view):
                anon,paths=self.call(view,456,body="")
                self.assertEqual((anon["statusCode"],paths),(401,[]))
                member,paths=self.call(view,123)
                self.assertEqual((member["statusCode"],paths),(403,[f.EXECUTION_POLICY]))
                manager,paths=self.call(view,456)
                self.assertEqual(manager["statusCode"],200)
                self.assertIn("no-store",manager["headers"]["Cache-Control"])
                data=json.loads(manager["body"])
                self.assertNotIn("checked_at",data)
                self.assertNotIn("max_user_ids",data)
                if view=="execution_access":
                    self.assertEqual(data,{"type":"execution_access","allowed":True})
                    self.assertEqual(paths,[f.EXECUTION_POLICY])
                else:
                    self.assertEqual(data["type"],"execution")
                    self.assertEqual(paths,[f.EXECUTION_POLICY,f.EXECUTION_BOARD])

    def test_stale_or_partial(self):
        for kwargs in [dict(differs=True),dict(policy={"updated_at":NOW-151,"max_user_ids":["456"]}),dict(policy={"updated_at":NOW,"max_user_ids":[456]})]:
            with self.subTest(kwargs=kwargs):
                answer,_=self.call("execution",456,**kwargs)
                self.assertEqual(answer["statusCode"],503)

    def test_original_okr_permission_separate(self):
        self.assertEqual(self.call(None,123)[0]["statusCode"],200)
        self.assertEqual(self.call(None,456)[0]["statusCode"],403)


class ReadOnlyProjection(unittest.TestCase):
    def test_deduplicated_viewer_allowlist(self):
        staff={"x":{a.MAX_ID:"123"},"y":{a.MAX_ID:"123"},"z":{a.MAX_ID:"456"},"w":{a.MAX_ID:"789"}}
        self.assertEqual(d.eligible(staff,{"123","456","789","012"},{"123","456"}),["456"])

    def test_no_sensitive_fields_or_double_count(self):
        date=datetime.fromisoformat('2026-12-21T14:00:00+05:00')
        viewer=a.Viewer("","",False,True)
        p=a.Participant("memberId","empId","Employee A","ТУ 1","Исполнитель","","В работе","Private duty","Private note")
        q=a.Participant("memberId2","empId2","Employee B","ТУ 2","Соисполнитель","","В работе","Private duty","Private note")
        t=a.Assignment("taskId","Task","","","Несколько подразделений","","2026-12-20","Private result",a.ACTIVE,a.ACTIVE,"Private detail",(p,q),a.INDIVIDUAL)
        report=ar.Report("rId","taskId","Итоговый",a.WAITING,"2026-12-20","","Private contents","https://example.test/secret",({"file":"masked"},),"","","Private note","version","memberId",ar.PERSONAL)
        overview=ar.Overview(viewer,{"taskId":t},{"rId":report},{"taskId":[report]})
        snap=d.projection(viewer,[t],["ТУ 1","ТУ 2","ТУ 3","ТУ 4"],overview,date)
        self.assertEqual(len(snap["tasks"]),1)
        self.assertEqual(snap["tasks"][0]["reports"][0]["participant"],"Employee A")
        self.assertEqual(snap["tasks"][0]["reports"][0]["due"],"2026-12-20")
        raw=json.dumps(snap,ensure_ascii=False)
        for secretish in ("empId","taskId","memberId","rId","example.test","masked","Private","max_user_ids"):
            self.assertNotIn(secretish,raw)


if __name__=="__main__":
    unittest.main()
