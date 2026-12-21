import json
import tempfile
import unittest
from pathlib import Path

from arc2dia import add_bookmarks, arc_sidebar_bookmarks


DEFAULT = {"default": {}}
SECOND = {"custom": {"_0": {"directoryBasename": "Profile 1"}}}


def space(title, profile, pinned, *, modern=True):
    result = {"title": title, "profile": profile}
    if modern:
        result["newContainerIDs"] = [{"unpinned": {}}, "regular", {"pinned": {}}, pinned]
    else:
        result["containerIDs"] = ["unpinned", "regular", "pinned", pinned]
    return result


def tab(title, url="https://example.test/"):
    return {"data": {"tab": {"savedTitle": title, "savedURL": url}}}


class BookmarkTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def sidebar(self, *containers):
        path = self.root / "StorableSidebar.json"
        path.write_text(json.dumps({"sidebar": {"containers": containers}}), encoding="utf-8")
        return arc_sidebar_bookmarks(self.root)

    def test_all_containers_keep_favorites_first_and_merge_duplicate_items(self):
        pins = ["p", {"childrenIds": ["f"]}]
        nodes = self.sidebar(
            {"spaces": ["work", space("Work", DEFAULT, "p")], "items": pins + [
                "f", {"title": "Folder", "childrenIds": ["one"]},
                "one", tab("First pin"),
            ]},
            {"topAppsContainerIDs": [DEFAULT, "favorites"], "items": [
                "favorites", {"childrenIds": ["favorite"]},
                "favorite", tab("Favorite"),
            ]},
            {"spaces": ["work", space("Work", DEFAULT, "p"),
                        "personal", space("Personal", SECOND, "legacy", modern=False)],
             "topAppsContainerIDs": [DEFAULT, "favorites"],
             "items": pins + [
                 "favorites", {"childrenIds": ["favorite"]},
                 "favorite", tab("Favorite"),
                 "f", {"title": "Folder", "childrenIds": ["one", "two"]},
                 "one", tab("First pin"),
                 "two", tab("Second pin"),
                 "legacy", {"childrenIds": ["other"]},
                 "other", tab("Legacy pin"),
             ]},
        )
        self.assertEqual([n["name"] for n in nodes["Default"]], ["Favorite", "Arc: Work"])
        folder = nodes["Default"][1]["children"][0]
        self.assertEqual([n["name"] for n in folder["children"]], ["First pin", "Second pin"])
        self.assertEqual(nodes["Profile 1"][0]["children"][0]["name"], "Legacy pin")

    def test_malformed_references_and_cycles_leave_valid_siblings(self):
        work = space("Work", DEFAULT, {"invalid": "root"})
        work["containerIDs"] = ["pinned", "p"]
        nodes = self.sidebar({
            "topAppsContainerIDs": [{"custom": []}, "p", DEFAULT, ["bad root"]],
            "spaces": ["bad", {}, "work", work, "unpaired"],
            "items": ["p", {"childrenIds": [{"bad": "reference"}, "missing", "f", "malformed", "ok"]},
                      "f", {"childrenIds": ["f", "p", "inside"]},
                      "inside", tab("Nested"), "malformed", {"data": {"tab": ["bad"]}},
                      "ok", tab("Direct")],
        })
        children = nodes["Default"][0]["children"]
        self.assertEqual(children[0]["children"][0]["name"], "Nested")
        self.assertEqual(children[1]["name"], "Direct")

    def test_empty_modern_root_falls_back_to_legacy(self):
        work = space("Work", DEFAULT, "empty")
        work["containerIDs"] = ["pinned", "old"]
        nodes = self.sidebar({"spaces": ["work", work], "items": [
            "empty", {"childrenIds": []}, "old", {"childrenIds": ["pin"]}, "pin", tab("Legacy"),
        ]})
        self.assertEqual(nodes["Default"][0]["children"][0]["name"], "Legacy")

    def test_existing_bookmark_roots_and_descendants_reserve_ids(self):
        favorites = {"topAppsContainerIDs": [DEFAULT, "top"],
                     "items": ["top", {"childrenIds": ["fav"]}, "fav", tab("Favorite")]}
        pinned = {"spaces": ["p", space("Work", DEFAULT, "pins")],
                  "items": ["pins", {"childrenIds": ["k"]}, "k", tab("Pinned")]}
        nodes = self.sidebar(favorites, pinned)["Default"]
        path = self.root / "Bookmarks"
        old = {"type": "url", "name": "Old", "id": "101"}
        other = {"id": "3", "children": [{"id": "800", "children": [{"id": "999"}]}]}
        path.write_text(json.dumps({"roots": {"bookmark_bar": {"id": "2", "children": [old]},
                                            "other": other, "extra": {"id": "1000"}},
                                    "checksum": "stale", "version": 1}), encoding="utf-8")

        self.assertEqual(add_bookmarks(self.root, nodes), 2)

        written = json.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("checksum", written)
        self.assertEqual(written["roots"]["other"], other)
        children = written["roots"]["bookmark_bar"]["children"]
        self.assertEqual([node["name"] for node in children], ["Favorite", "Arc: Work", "Old"])
        self.assertEqual([children[0]["id"], children[1]["id"], children[1]["children"][0]["id"]],
                         ["1001", "1002", "1003"])
        self.assertEqual(children[2], old)
        self.assertNotIn("id", nodes[0])


if __name__ == "__main__":
    unittest.main()
