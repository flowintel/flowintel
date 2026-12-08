import json
from datetime import datetime, timezone

import pytest

from app import db
from app.db_class.db import (
    Case_Template,
    Case_Template_Galaxy_Tags,
    Case_Template_Tags,
    Cluster,
    Galaxy,
    Note_Template_Model,
    Tags,
    Task_Template,
    Task_Template_Galaxy_Tags,
    Task_Template_Tags,
    Taxonomy,
    User,
)


@pytest.fixture
def signed_in_client(app, client):
    with app.app_context():
        admin = User.query.filter_by(email="admin@admin.admin").one()
        user_id = admin.get_id()
    with client.session_transaction() as session:
        session["_user_id"] = user_id
        session["_fresh"] = True
    return client


@pytest.mark.parametrize(
    "endpoint, model, items_key",
    [
        ("/templating/get_page_case_templates", Case_Template, "templates"),
        ("/templating/get_page_task_templates", Task_Template, "templates"),
        ("/tools/note_template/get_by_page", Note_Template_Model, "notes"),
    ],
)
def test_template_title_order_is_applied_before_pagination(app, signed_in_client, endpoint, model, items_key):
    with app.app_context():
        titles = ["C", "A", "K", "J", "G", "D", "F", "I", "B", "H", "E", "B"]
        timestamp = datetime.now(timezone.utc)
        templates = [model(title=title, last_modif=timestamp) for title in titles]
        db.session.add_all(templates)
        db.session.flush()
        rows = [(template.id, template.title) for template in templates]
        db.session.commit()

    for order in ("desc", "asc", "true"):
        expected = sorted(rows, key=lambda row: row[1], reverse=order == "desc")
        for page_number, expected_page in enumerate((expected[:10], expected[10:]), start=1):
            response = signed_in_client.get(
                endpoint, query_string={"page": page_number, "per_page": 10, "title": order},
            )
            assert response.status_code == 200
            data = response.json
            assert data["total"] == len(rows)
            assert data["nb_pages"] == 2
            assert [(template["id"], template["title"]) for template in data[items_key]] == expected_page


@pytest.mark.parametrize(
    "kind, model, tag_link, owner_column, cluster_link",
    [
        ("case", Case_Template, Case_Template_Tags, "case_id", Case_Template_Galaxy_Tags),
        ("task", Task_Template, Task_Template_Tags, "task_id", Task_Template_Galaxy_Tags),
    ],
)
def test_template_pagination_counts_distinct_matches(
    app, signed_in_client, kind, model, tag_link, owner_column, cluster_link,
):
    with app.app_context():
        tags = [Tags(name=f"review:{i}", taxonomy=Taxonomy(name=f"review-{i}")) for i in range(2)]
        galaxies = [Galaxy(name=f"review galaxy {i}") for i in range(2)]
        db.session.add_all(tags + galaxies)
        db.session.flush()
        clusters = [Cluster(name=f"review cluster {i}", galaxy_id=galaxy.id) for i, galaxy in enumerate(galaxies)]
        templates = [
            model(title=f"Review template {i:02}", last_modif=datetime.now(timezone.utc))
            for i in range(11)
        ]
        db.session.add_all(clusters + templates)
        db.session.flush()
        ids = [template.id for template in templates]
        for i, template_id in enumerate(ids):
            for tag, cluster in zip(tags[:1] if i < 10 else tags, clusters):
                db.session.add(tag_link(tag_id=tag.id, **{owner_column: template_id}))
                db.session.add(cluster_link(cluster_id=cluster.id, template_id=template_id))
        db.session.commit()

    def page(number=1, **filters):
        response = signed_in_client.get(
            f"/templating/get_page_{kind}_templates",
            query_string={"page": number, "per_page": 10, "title": "true", **filters},
        )
        assert response.status_code == 200
        data = response.json
        return [template["id"] for template in data["templates"]], data["nb_pages"], data["total"]

    tags = json.dumps(["review:0", "review:1"])
    clusters = json.dumps(["review cluster 0", "review cluster 1"])
    assert page(tags=tags, clusters=clusters) == (ids[:10], 2, 11)
    assert page(2, tags=tags, clusters=clusters) == (ids[10:], 2, 11)
    descending_ids = list(reversed(ids))
    assert page(title="desc", tags=tags, clusters=clusters) == (descending_ids[:10], 2, 11)
    assert page(2, title="desc", tags=tags, clusters=clusters) == (descending_ids[10:], 2, 11)
    assert page(tags=tags, or_and_taxo="false") == (ids[10:], 1, 1)
    assert page(taxonomies=json.dumps(["review-0", "review-1"]), or_and_taxo="false") == (ids[10:], 1, 1)
    assert page(clusters=clusters, or_and_galaxies="false") == (ids[10:], 1, 1)
    assert page(galaxies=json.dumps(["review galaxy 0", "review galaxy 1"]), or_and_galaxies="false") == (
        ids[10:], 1, 1,
    )
    assert page(tags=json.dumps(["review:0", "!review:1"]), or_and_taxo="false") == (ids[:10], 1, 10)

    response = signed_in_client.post(f"/templating/delete_{kind}/{ids[-1]}")
    assert response.status_code == 200
    assert page(2, tags=tags) == ([], 1, 10)


def test_note_template_pagination_returns_updated_bounds_after_delete(app, signed_in_client):
    with app.app_context():
        db.session.add_all([Note_Template_Model(title=f"Review note {i:02}") for i in range(11)])
        db.session.commit()

    url = "/tools/note_template/get_by_page?page=2&per_page=10"
    response = signed_in_client.get(url)
    assert response.status_code == 200
    assert response.json["total"] == 11
    assert response.json["nb_pages"] == 2
    [last_note] = response.json["notes"]

    response = signed_in_client.post(f'/tools/delete_note_template/{last_note["id"]}')
    assert response.status_code == 200
    response = signed_in_client.get(url)
    assert response.status_code == 200
    assert response.json == {"notes": [], "nb_pages": 1, "total": 10}
