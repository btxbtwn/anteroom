"""#2306: a generated draft carries the weight its Mercari package already answers."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from anteroom.database import Base, load_models
from anteroom.models.conversation import Conversation
from anteroom.services import listing_persistence
from anteroom.services.listing_generate import persist_generated_listing
from anteroom.services.validation import validate_listing


@pytest.fixture
def db():
    load_models()
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add(Conversation(id="shirt", title="Shirt", status="draft", notes="{}"))
    session.commit()
    yield session
    session.close()
    engine.dispose()


def _generate(db, **fields):
    parsed = {"title": "RedHead L Utility Work Shirt Black", "price": 20,
              "ebay_specifics": {"type": "Button-Up"}, **fields}
    listing = persist_generated_listing(db, "shirt", "", parsed=parsed, announce=False)
    assert listing is not None
    return listing


def _weight_errors(listing):
    result = validate_listing(dict(listing), 5)
    return [issue for issue in result.errors if issue["field"] == "weight_oz"]


@pytest.mark.parametrize("weight", [{"weight_lb": 0, "weight_oz": 0}, {"weight_oz": 0}, {}])
@pytest.mark.parametrize(("package", "expected"), [
    ({"pounds": 1, "ounces": 0}, (1, 0)),
    ({"pounds": 1, "ounces": 2}, (1, 2)),
    ({"pounds": "0", "ounces": "8.2"}, (0, 9)),
])
def test_a_draft_without_weight_takes_its_mercari_package_weight(db, weight, package, expected):
    listing = _generate(db, **weight, mercari_specifics={"package": package})
    assert (listing["weight_lb"], listing["weight_oz"]) == expected
    assert listing["mercari_specifics"]["package"] == package
    assert not _weight_errors(listing)


def test_one_pound_and_no_ounces_is_already_a_weight(db):
    listing = _generate(db, weight_lb=1, weight_oz=0, mercari_specifics={"package": {"pounds": 2, "ounces": 0}})
    assert (listing["weight_lb"], listing["weight_oz"]) == (1, 0)


def test_a_model_weight_is_kept(db):
    listing = _generate(db, weight_lb=0, weight_oz=12, mercari_specifics={"package": {"pounds": 1, "ounces": 0}})
    assert (listing["weight_lb"], listing["weight_oz"]) == (0, 12)


@pytest.mark.parametrize("mercari", [{}, {"package": {}}, {"package": {"pounds": 0, "ounces": 0}},
                                     {"package": {"pounds": "", "ounces": "lots"}}])
def test_no_weight_is_invented_without_a_package_weight(db, mercari):
    listing = _generate(db, weight_lb=0, weight_oz=0, mercari_specifics=mercari)
    assert not (listing.get("weight_lb") or listing.get("weight_oz"))
    assert _weight_errors(listing)


def test_a_seller_locked_weight_is_not_replaced(db):
    seed = {"title": "Shirt", "weight_lb": 0, "weight_oz": 0, "seller_fields": ["weight_lb", "weight_oz"]}
    listing_persistence.save_revision(db, "shirt", seed, "test")
    listing = _generate(db, weight_lb=0, weight_oz=0, mercari_specifics={"package": {"pounds": 1, "ounces": 0}})
    assert (listing["weight_lb"], listing["weight_oz"]) == (0, 0)
