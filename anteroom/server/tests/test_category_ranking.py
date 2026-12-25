from __future__ import annotations

import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base
from anteroom.models.catalog import CategoryTreeNode
from anteroom.services.category_selection import _leaves_matching_query

TITLE = "GB Girls XL Oatmeal Cat Graphic Tee Cap Sleeve Hi-Low"

PATHS = [
    "Business & Industrial > Fasteners & Hardware > Fastener Nuts > Tee Nuts",
    "Toys & Collectibles > Dress Up & Pretend Play > Play Teepees",
    "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops",
    "Clothing, Shoes & Accessories > Women > Women's Clothing > Tops > Graphic Tees",
]


class CategoryRankingTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.db = sessionmaker(bind=engine)()
        for i, path in enumerate(PATHS):
            self.db.add(CategoryTreeNode(
                marketplace="ebay", category_id=str(i), parent_id="", path=path,
                label=path.rsplit(">", 1)[-1].strip(), is_leaf=True, has_children=False,
            ))
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def test_catalog_fallback_does_not_hydrate_the_entire_tree(self):
        from sqlalchemy import event
        from anteroom.services.catalog_index import _lexical_fallback

        self.db.expunge_all()
        loaded = []

        def record_load(node, _context):
            loaded.append(node.category_id)

        event.listen(CategoryTreeNode, "load", record_load)
        try:
            hits = _lexical_fallback(self.db, TITLE, marketplace="ebay", kind="category", top_k=15, path_prefix="")
        finally:
            event.remove(CategoryTreeNode, "load", record_load)
        self.assertEqual([hit["id"] for hit in hits], ["3", "0"])
        self.assertEqual(loaded, [], "Category ranking must not allocate an ORM object for every leaf")

    def test_a_token_must_be_a_whole_word(self):
        """"tee" is not a match for "Teepees" — substring scoring put a t-shirt
        under Play Teepees and Fastener Nuts."""
        paths = [n.path for n in _leaves_matching_query(self.db, "ebay", TITLE)]
        self.assertNotIn(PATHS[1], paths)

    def test_the_clothing_leaf_outranks_the_hardware_one(self):
        """Ties used to break alphabetically, so "Business & Industrial" won."""
        paths = [n.path for n in _leaves_matching_query(self.db, "ebay", TITLE)]
        self.assertEqual(paths[0], PATHS[3])
        self.assertLess(paths.index(PATHS[3]), paths.index(PATHS[0]))

    def test_a_prefix_is_applied_by_the_database(self):
        rows = _leaves_matching_query(
            self.db, "ebay", TITLE,
            "Clothing, Shoes & Accessories > Women",
        )
        self.assertTrue(rows)
        for node in rows:
            self.assertTrue(node.path.startswith("Clothing, Shoes & Accessories > Women"))

    def test_a_label_cannot_act_as_a_wildcard(self):
        """Paths carry % and _ in the wild; they must not widen the LIKE."""
        self.db.add(CategoryTreeNode(
            marketplace="ebay", category_id="99", parent_id="", path="Odd > 100%_Cotton Tee",
            label="100%_Cotton Tee", is_leaf=True, has_children=False,
        ))
        self.db.commit()
        rows = _leaves_matching_query(self.db, "ebay", TITLE, "Odd")
        self.assertEqual([n.path for n in rows], ["Odd > 100%_Cotton Tee"])

    def test_apparel_intent_drops_hardware_candidates(self):
        """Semble/lexical hits can still surface Tee Nuts; choices must not."""
        from anteroom.services.category_selection import _collect_choices

        with patch(
            "anteroom.services.category_selection.search_catalog",
            return_value=[
                {"id": "0", "path": PATHS[0], "label": "Tee Nuts"},
                {"id": "3", "path": PATHS[3], "label": "Graphic Tees"},
            ],
        ):
            choices, _nodes = _collect_choices(
                self.db,
                ["ebay"],
                "women tee",
                {},
                "",
                analysis="category: Women's Graphic T-Shirt\nDepartment: Women",
                notes="",
            )
        paths = [row["path"] for row in choices["ebay"]]
        self.assertNotIn(PATHS[0], paths)
        self.assertIn(PATHS[3], paths)

    def test_tube_tops_stay_out_unless_listing_says_tube(self):
        from anteroom.services.category_selection import _usable_search_node

        tube = CategoryTreeNode(
            marketplace="etsy", category_id="t", parent_id="",
            path="Clothing > Women's Clothing > Tops & Tees > Crop & Tube Tops > Tube Tops",
            label="Tube Tops", is_leaf=True, has_children=False,
        )
        self.assertFalse(_usable_search_node(
            tube, apparel=True, women_tops=True,
            context="Women scoop neck graphic tee",
        ))
        self.assertTrue(_usable_search_node(
            tube, apparel=True, women_tops=True,
            context="Women black tube top",
        ))

    def test_jersey_fabric_does_not_offer_the_jerseys_leaf(self):
        from anteroom.services.category_selection import _usable_search_node

        jersey = CategoryTreeNode(
            marketplace="depop", category_id="jersey", parent_id="",
            path="Women > Tops > Jerseys",
            label="Jerseys", is_leaf=True, has_children=False,
        )
        self.assertFalse(_usable_search_node(
            jersey, apparel=True, women_tops=True,
            context="Women cotton jersey graphic t-shirt",
        ))
        self.assertTrue(_usable_search_node(
            jersey, apparel=True, women_tops=True,
            context="Women vintage basketball jersey",
        ))

    def test_tank_tops_stay_out_unless_listing_says_tank(self):
        from anteroom.services.category_selection import _usable_search_node

        tank = CategoryTreeNode(
            marketplace="poshmark", category_id="tank", parent_id="",
            path="Women > Tops > Tank Tops",
            label="Tank Tops", is_leaf=True, has_children=False,
        )
        self.assertFalse(_usable_search_node(
            tank, apparel=True, women_tops=True,
            context="Women Faded Glory short sleeve graphic tee",
        ))
        self.assertTrue(_usable_search_node(
            tank, apparel=True, women_tops=True,
            context="Women Faded Glory sleeveless tank",
        ))

    def test_tunics_stay_out_unless_listing_says_tunic(self):
        from anteroom.services.category_selection import _usable_search_node

        tunic = CategoryTreeNode(
            marketplace="etsy", category_id="tunic", parent_id="",
            path="Clothing > Women's Clothing > Tops & Tees > Tunics",
            label="Tunics", is_leaf=True, has_children=False,
        )
        self.assertFalse(_usable_search_node(
            tunic, apparel=True, women_tops=True,
            context="Women notations floral button-up blouse short sleeve",
        ))
        self.assertTrue(_usable_search_node(
            tunic, apparel=True, women_tops=True,
            context="Women notations floral tunic top",
        ))

    def test_mens_item_drops_womens_category_candidates(self):
        """A keyword match must not override the explicitly stated department."""
        from anteroom.services.category_selection import _collect_choices

        wrong_path = "Sporting Goods > Camping & Hiking > Clothing > Women's > Shirts, Tops & Sweaters"
        right_path = "Clothing, Shoes & Accessories > Men > Men's Clothing > Shirts > T-Shirts"
        for category_id, path in (("wrong", wrong_path), ("right", right_path)):
            self.db.add(CategoryTreeNode(
                marketplace="ebay", category_id=category_id, parent_id="", path=path,
                label=path.rsplit(">", 1)[-1].strip(), is_leaf=True, has_children=False,
            ))
        self.db.commit()

        with patch(
            "anteroom.services.category_selection.search_catalog",
            return_value=[
                {"id": "wrong", "path": wrong_path, "label": "Shirts, Tops & Sweaters"},
                {"id": "right", "path": right_path, "label": "T-Shirts"},
            ],
        ):
            choices, _nodes = _collect_choices(
                self.db,
                ["ebay"],
                "men t-shirt",
                {},
                "",
                analysis="- category: T-Shirt\n- department: Men",
            )

        self.assertEqual([row["path"] for row in choices["ebay"]], [right_path])

    def test_boys_pants_find_poshmarks_unisex_kids_bottoms(self):
        """Poshmark has no Boys or Pants leaf for kids, only Kids > Bottoms.

        The only word matches were adult Pants leaves, which the department
        filter rightly drops, and generation stopped with no candidates.
        """
        from anteroom.services.category_selection import _collect_choices

        paths = [
            "Kids",
            "Kids > Accessories > Belts",
            "Kids > Bottoms > Casual",
            "Kids > Bottoms > Jeans",
            "Men > Pants > Chinos & Khakis",
            "Women > Pants & Jumpsuits > Trousers",
        ]
        for path in paths:
            self.db.add(CategoryTreeNode(
                marketplace="poshmark", category_id=path, parent_id="", path=path,
                label=path.rsplit(">", 1)[-1].strip(),
                is_leaf=path != "Kids", has_children=path == "Kids",
            ))
        self.db.commit()

        with patch(
            "anteroom.services.category_selection.search_catalog",
            return_value=[
                {"id": "Men > Pants > Chinos & Khakis", "path": "Men > Pants > Chinos & Khakis"},
            ],
        ):
            choices, _nodes = _collect_choices(
                self.db,
                ["poshmark"],
                "boys Pants Boys'",
                {},
                "",
                analysis="- category: Boys' Pants\n- size: 14",
            )

        found = [row["path"] for row in choices["poshmark"]]
        self.assertIn("Kids > Bottoms > Casual", found)
        self.assertTrue(all(path.startswith("Kids >") for path in found))


class CategorySearchBatchingTest(unittest.TestCase):
    """Regression tests ensuring category search & selection stay O(1) in SQL queries."""

    def setUp(self):
        from anteroom.models.catalog import CategorySchema, CategoryTree
        from anteroom.services.registry import WOMEN_TOPS_SEEDS

        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(
            self.engine,
            tables=[CategoryTree.__table__, CategoryTreeNode.__table__, CategorySchema.__table__],
        )
        self.db = sessionmaker(bind=self.engine)()
        self.markets = ["general", "ebay", "poshmark", "mercari", "depop"]
        for mp in self.markets:
            self.db.add(CategoryTree(marketplace=mp, status="complete", roots_loaded=True))
            for i in range(25):
                path = f"Clothing > Women > Tops > Graphic Tee {i}"
                self.db.add(CategoryTreeNode(
                    marketplace=mp, category_id=f"{mp}_{i}", parent_id="",
                    path=path, label=f"Graphic Tee {i}", is_leaf=True, has_children=False,
                ))
            # Non-leaf node to verify leaf filtering parity.
            self.db.add(CategoryTreeNode(
                marketplace=mp, category_id=f"{mp}_branch", parent_id="",
                path="Clothing > Women > Tops", label="Tops", is_leaf=False, has_children=True,
            ))
            for idx, seed_path in enumerate(WOMEN_TOPS_SEEDS.get(mp) or []):
                # Deliberately lowercase the first eBay seed to exercise case-insensitive fallback.
                stored_path = seed_path.lower() if (mp == "ebay" and idx == 0) else seed_path
                self.db.add(CategoryTreeNode(
                    marketplace=mp, category_id=f"{mp}_seed_{idx}", parent_id="",
                    path=stored_path, label=stored_path.rsplit(">", 1)[-1].strip(),
                    is_leaf=True, has_children=False,
                ))
        for i in range(15):
            self.db.add(CategorySchema(
                id=f"sch_{i}",
                general_path=f"Women > Tops > Schema {i}",
                marketplace="ebay",
                category_path=f"Clothing > Women > Tops > Schema {i}",
                fields=[{"name": f"Field{i}"}],
            ))
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _count_queries(self, fn):
        from sqlalchemy import event

        queries: list[str] = []

        def record(_conn, _cursor, statement, _params, _context, _executemany):
            queries.append(statement)

        self.db.expunge_all()
        event.listen(self.engine, "before_cursor_execute", record)
        try:
            result = fn()
        finally:
            event.remove(self.engine, "before_cursor_execute", record)
        return len(queries), result

    def test_search_catalog_is_o1_queries_for_5_vs_25_category_hits(self):
        from types import SimpleNamespace
        from anteroom.services import catalog_index

        def make_index(n: int):
            items = [
                SimpleNamespace(
                    chunk=SimpleNamespace(content="kind: category\nmarketplace: ebay\nid: ebay_branch\n\nbranch"),
                    score=2.0,
                ),
                *[
                    SimpleNamespace(
                        chunk=SimpleNamespace(content=f"kind: category\nmarketplace: ebay\nid: ebay_{i}\n\nbody"),
                        score=1.0 - i * 0.01,
                    )
                    for i in range(n)
                ],
            ]
            return SimpleNamespace(search=lambda _query, top_k=10: items[:top_k])

        def run(n: int):
            with (
                patch.object(catalog_index, "_has_shared_categories", return_value=True),
                patch.object(catalog_index._SHARED_CATEGORIES, "index", make_index(n)),
            ):
                return catalog_index.search_catalog(
                    self.db, "women tee", marketplace="ebay", kind="category", top_k=n, ensure=False,
                )

        q5, res5 = self._count_queries(lambda: run(5))
        q25, res25 = self._count_queries(lambda: run(25))

        self.assertEqual(q5, 1)
        self.assertEqual(q25, 1)
        self.assertEqual([r["id"] for r in res5], [f"ebay_{i}" for i in range(5)])
        self.assertEqual([r["id"] for r in res25], [f"ebay_{i}" for i in range(25)])

    def test_search_catalog_is_o1_queries_for_mixed_category_and_schema_hits(self):
        from types import SimpleNamespace
        from anteroom.services import catalog_index

        def run(n_cat: int, n_schema: int):
            cat_items = [
                SimpleNamespace(
                    chunk=SimpleNamespace(
                        content=f"kind: category\nmarketplace: {self.markets[i % 5]}\nid: {self.markets[i % 5]}_{i}\n\nbody"
                    ),
                    score=1.0 - i * 0.01,
                )
                for i in range(n_cat)
            ]
            # Last schema uses a stale ID so general_path fallback is exercised too.
            schema_items = [
                SimpleNamespace(
                    chunk=SimpleNamespace(
                        content=(
                            f"kind: schema\nmarketplace: ebay\n"
                            f"id: {'stale_' + str(i) if i == n_schema - 1 else 'sch_' + str(i)}\n"
                            f"general_path: Women > Tops > Schema {i}\n\nbody"
                        )
                    ),
                    score=0.5 - i * 0.01,
                )
                for i in range(n_schema)
            ]
            with (
                patch.object(catalog_index, "_has_shared_categories", return_value=True),
                patch.object(
                    catalog_index._SHARED_CATEGORIES,
                    "index",
                    SimpleNamespace(search=lambda _query, top_k=10: cat_items[:top_k]),
                ),
                patch.object(
                    catalog_index,
                    "_state",
                    return_value=SimpleNamespace(index=SimpleNamespace(search=lambda _query, top_k=10: schema_items[:top_k])),
                ),
            ):
                return catalog_index.search_catalog(
                    self.db, "women tee", kind="all", top_k=n_cat + n_schema, ensure=False,
                )

        q_small, res_small = self._count_queries(lambda: run(3, 2))
        q_large, res_large = self._count_queries(lambda: run(15, 10))

        # 1 batched CategoryTreeNode query + 1 CategorySchema PK query + 1 general_path fallback query
        self.assertEqual(q_small, 3)
        self.assertEqual(q_large, 3)
        self.assertEqual(len(res_small), 5)
        self.assertEqual(len(res_large), 25)
        self.assertEqual([r["id"] for r in res_small[:3]], [f"{self.markets[i % 5]}_{i}" for i in range(3)])
        self.assertEqual([r["id"] for r in res_small[3:]], ["sch_0", "sch_1"])
        self.assertEqual([r["id"] for r in res_large[:15]], [f"{self.markets[i % 5]}_{i}" for i in range(15)])
        self.assertEqual([r["id"] for r in res_large[15:]], [f"sch_{i}" for i in range(10)])

    def test_first_choices_and_collect_choices_are_o1_queries_for_5_vs_15_hits(self):
        from anteroom.services import category_selection
        from anteroom.services.registry import WOMEN_TOPS_SEEDS

        def run(hits_per_mp: int):
            def fake_search(_db, _query, *, marketplace=None, kind="category", top_k=15, path_prefix="", ensure=True):
                # Include a non-leaf hit first to ensure DB leaf verification still drops it.
                return [
                    {"id": f"{marketplace}_branch", "path": "Clothing > Women > Tops", "label": "Tops"},
                    *[
                        {
                            "id": f"{marketplace}_{i}",
                            "path": f"Clothing > Women > Tops > Graphic Tee {i}",
                            "label": f"Graphic Tee {i}",
                        }
                        for i in range(hits_per_mp)
                    ],
                ]

            with patch.object(category_selection, "search_catalog", side_effect=fake_search):
                return category_selection._first_choices(
                    self.db,
                    self.markets,
                    "Women's Graphic T-Shirt\nDepartment: Women",
                    "",
                    "",
                )

        q5, (_sel5, _pref5, _q5, choices5, _nodes5) = self._count_queries(lambda: run(5))
        q15, (_sel15, _pref15, _q15, choices15, _nodes15) = self._count_queries(lambda: run(15))

        # Exact same O(1) query count regardless of hit count:
        # 1 CategoryTree batch + 5 hit-node batches + 5 seed exact batches + 1 eBay case-insensitive seed batch = 12
        self.assertEqual(q5, q15)
        self.assertLessEqual(q15, 12)

        for mp in self.markets:
            seed_count = len(WOMEN_TOPS_SEEDS.get(mp) or [])
            ids5 = [row["id"] for row in choices5[mp]]
            ids15 = [row["id"] for row in choices15[mp]]
            # Non-leaf branch must be excluded.
            self.assertNotIn(f"{mp}_branch", ids5)
            self.assertNotIn(f"{mp}_branch", ids15)
            # Seeds appear first in exact order, followed by search hits in exact order (capped at DEFAULT_TOP_K).
            expected_seeds = [f"{mp}_seed_{idx}" for idx in range(seed_count)]
            self.assertEqual(ids5[:seed_count], expected_seeds)
            self.assertEqual(ids5[seed_count:], [f"{mp}_{i}" for i in range(5)])
            self.assertEqual(ids15[:seed_count], expected_seeds)
            self.assertEqual(ids15[seed_count:], [f"{mp}_{i}" for i in range(15 - seed_count)])
