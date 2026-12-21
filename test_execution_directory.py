import os
import unittest
from datetime import datetime
from unittest.mock import patch
import assignment_reports as ar
import assignments as a
import execution_dashboard as d

class MockDirectory:
    def __init__(self,status,expected):
        self.payload = {
            a.PARTICIPANTS:[{"_id":"Person1","Поручение":[{"row_id":"Task1"}],"Сотрудник":[{"row_id":"Staff1"}],"Роль":"Исполнитель"}],
            a.TASKS:[{"_id":"Task1","Поручение":None,"Ожидаемый результат":expected,
                      "Срок исполнения":"2026-12-22","Состояние":status},
                     {"_id":"PlaceHolder","Состояние":"В работе"}]}
    def list_rows(self,name):
        return self.payload[name]

class ExecutionPatch(unittest.TestCase):
    def test_exact_full_directory_including_child_paths(self):
        found=d.organization_directory({
            "a":"ТУ 1","b":"ТУ 1 / Отдел 1","c":"Отдельный отдел",
            "d":"Управление / Отдел / Группа","e":"ТУ 1 / Отдел 1","f":""})
        self.assertEqual(set(found),{"ТУ 1","ТУ 1 / Отдел 1","Отдельный отдел",
            "Управление","Управление / Отдел","Управление / Отдел / Группа"})
    def test_existing_linked_row_is_not_changed_and_report_state_is_real(self):
        viewer=a.Viewer("","",False,True)
        staff={"Staff1":{"ФИО":"Example","Управление":[{"row_id":"Unit1"}]}}
        units={"Unit1":"Отдельный отдел"}
        client=MockDirectory("В работе",{"text":"Источник карточки"})
        with patch.dict(os.environ,{"SGSN_ASSIGNMENTS_GROUPS_ENABLED":"1"}):
            self.assertEqual(a.read_assignments(client,viewer,staff,units),[])
            ordinary=a.Viewer("Staff1","Отдельный отдел",False,False)
            self.assertEqual(a.read_assignments(client,ordinary,staff,units,display_source_result=True),[])
            tasks=a.read_assignments(client,viewer,staff,units,display_source_result=True)
            self.assertEqual(len(tasks),1)
            stamp=datetime.fromisoformat("2026-12-21T14:00:00+05:00")
            public=d.projection(viewer,tasks,d.organization_directory(units),ar.Overview(viewer,{}, {}, {"Task1":[]}),stamp)["tasks"][0]
            self.assertEqual((public["title"],public["title_source"],public["state"],public["unit"]),
                             ("Источник карточки","expected","В работе","Отдельный отдел"))
            self.assertIsNone(client.payload[a.TASKS][0]["Поручение"])
            ignored=MockDirectory("Черновик","Источник карточки")
            self.assertEqual(a.read_assignments(ignored,viewer,staff,units,display_source_result=True),[])
