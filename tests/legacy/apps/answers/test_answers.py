import datetime
import http
import io
import re
import uuid
import zipfile
from collections import defaultdict
from http import HTTPStatus
from typing import Any, AsyncGenerator, Tuple, cast
from unittest.mock import AsyncMock, patch

import pytest
from pytest import Config, FixtureRequest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.legacy.apps.users.fixtures.users import _get_or_create_user
from tests.legacy.base import BaseTest
from tests.legacy.client import TestClient

from apps.activities.domain.activity_update import ActivityUpdate
from apps.activity_assignments.domain.assignments import ActivityAssignmentCreate
from apps.activity_assignments.service import ActivityAssignmentService
from apps.answers.crud import AnswerItemsCRUD
from apps.answers.crud.answers import AnswersCRUD, AnswersEHRCRUD
from apps.answers.db.schemas import AnswerItemSchema, AnswerNoteSchema, AnswerSchema
from apps.answers.domain import (
    AnswerEHR,
    AnswerNote,
    AppletAnswerCreate,
    AssessmentAnswerCreate,
    ClientMeta,
    EHRIngestionStatus,
    ItemAnswerCreate,
)
from apps.answers.service import AnswerService
from apps.applets.db.schemas import AppletSchema
from apps.applets.domain.applet_create_update import AppletUpdate
from apps.applets.domain.applet_full import AppletFull
from apps.applets.errors import InvalidVersionError
from apps.applets.service import AppletService
from apps.integrations.oneup_health.service.domain import EHRData
from apps.integrations.oneup_health.service.ehr_storage import EHRStorage
from apps.mailing.services import TestMail
from apps.schedule.domain.schedule import PublicEvent
from apps.schedule.service import ScheduleService
from apps.subjects.constants import Relation
from apps.subjects.db.schemas import SubjectSchema
from apps.subjects.domain import Subject, SubjectCreate
from apps.subjects.services import SubjectsService
from apps.users import User
from apps.users.cruds.user import UsersCRUD
from apps.users.domain import AppInfoOS, UserCreate, UserDeviceCreate
from apps.workspaces.crud.user_applet_access import UserAppletAccessCRUD
from apps.workspaces.db.schemas import UserAppletAccessSchema
from apps.workspaces.domain.constants import Role
from apps.workspaces.service.user_applet_access import UserAppletAccessService
from infrastructure.utility.redis_client import RedisCacheTest


@pytest.fixture(params=["none", "respondent", "subject"])
async def identifiers_query(request, tom_applet_subject: SubjectSchema):
    params_map = {
        "none": {},
        "respondent": {"respondentId": str(tom_applet_subject.user_id)},
        "subject": {"targetSubjectId": str(tom_applet_subject.id)},
    }
    return params_map[request.param]


def note_url_path_data(answer: AnswerSchema) -> dict[str, Any]:
    return {
        "applet_id": answer.applet_id,
        "answer_id": answer.id,
        "activity_id": answer.activity_history_id.split("_")[0],
    }


@pytest.fixture(scope="session", autouse=True)
async def sam(sam_create: UserCreate, global_session: AsyncSession, pytestconfig: Config) -> AsyncGenerator:
    crud = UsersCRUD(global_session)
    user = await _get_or_create_user(
        crud, sam_create, global_session, uuid.UUID("35c4ed0a-1a09-4c16-b555-6d6ad639ac05")
    )
    yield user
    if not pytestconfig.getoption("--keepdb"):
        await crud._delete(id=user.id)
        await global_session.commit()


@pytest.fixture(scope="session", autouse=True)
async def olive(olive_create: UserCreate, global_session: AsyncSession, pytestconfig: Config) -> AsyncGenerator:
    crud = UsersCRUD(global_session)
    user = await _get_or_create_user(
        crud, olive_create, global_session, uuid.UUID("b1f5f3e2-3c4b-4d2a-9f1e-8f3c6d7e9a12")
    )
    yield user
    if not pytestconfig.getoption("--keepdb"):
        await crud._delete(id=user.id)
        await global_session.commit()


@pytest.fixture(scope="session", autouse=True)
def sam_create() -> UserCreate:
    return UserCreate(
        email="sam@gettingcurious.com",
        password="Test12345!",
        first_name="Sam",
        last_name="Smith",
    )


@pytest.fixture(scope="session", autouse=True)
def olive_create() -> UserCreate:
    return UserCreate(
        email="olive@gettingcurious.com",
        password="Test12345!",
        first_name="Olive",
        last_name="Johnson",
    )


@pytest.fixture
async def applet_one_sam_respondent(session: AsyncSession, applet_one: AppletFull, tom: User, sam: User) -> AppletFull:
    await UserAppletAccessService(session, tom.id, applet_one.id).add_role(sam.id, Role.RESPONDENT)
    return applet_one


@pytest.fixture
async def applet_one_olive_respondent(
    session: AsyncSession, applet_one: AppletFull, tom: User, olive: User
) -> AppletFull:
    await UserAppletAccessService(session, tom.id, applet_one.id).add_role(olive.id, Role.RESPONDENT)
    return applet_one


@pytest.fixture
async def applet_one_sam_subject(session: AsyncSession, applet_one: AppletFull, sam: User) -> Subject:
    applet_id = applet_one.id
    user_id = sam.id
    query = select(SubjectSchema).where(SubjectSchema.user_id == user_id, SubjectSchema.applet_id == applet_id)
    res = await session.execute(query, execution_options={"synchronize_session": False})
    model = res.scalars().one()
    return Subject.model_validate(model)


@pytest.fixture
async def applet_one_olive_subject(session: AsyncSession, applet_one: AppletFull, olive: User) -> Subject:
    applet_id = applet_one.id
    user_id = olive.id
    query = select(SubjectSchema).where(SubjectSchema.user_id == user_id, SubjectSchema.applet_id == applet_id)
    res = await session.execute(query, execution_options={"synchronize_session": False})
    model = res.scalars().one()
    return Subject.model_validate(model)


@pytest.fixture
async def bob_reviewer_in_applet_with_reviewable_activity(
    session: AsyncSession, tom, bob, applet_with_reviewable_activity
) -> User:
    tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(
        tom.id, applet_with_reviewable_activity.id
    )
    assert tom_subject, "Must have an subject for submitting answers"
    await UserAppletAccessCRUD(session).save(
        UserAppletAccessSchema(
            user_id=bob.id,
            applet_id=applet_with_reviewable_activity.id,
            role=Role.REVIEWER,
            owner_id=tom.id,
            invitor_id=tom.id,
            meta=dict(subjects=[str(tom_subject.id)]),
            nickname=str(uuid.uuid4()),
        )
    )
    return bob


@pytest.fixture
async def lucy_manager_in_applet_with_reviewable_activity(session, tom, lucy, applet_with_reviewable_activity) -> User:
    await UserAppletAccessCRUD(session).save(
        UserAppletAccessSchema(
            user_id=lucy.id,
            applet_id=applet_with_reviewable_activity.id,
            role=Role.MANAGER,
            owner_id=tom.id,
            invitor_id=tom.id,
            meta=dict(),
            nickname=str(uuid.uuid4()),
        )
    )
    return lucy


@pytest.fixture
async def lucy_manager_in_applet_with_reviewable_flow(session, tom, lucy, applet_with_reviewable_flow) -> User:
    await UserAppletAccessCRUD(session).save(
        UserAppletAccessSchema(
            user_id=lucy.id,
            applet_id=applet_with_reviewable_flow.id,
            role=Role.MANAGER,
            owner_id=tom.id,
            invitor_id=tom.id,
            meta=dict(),
            nickname=str(uuid.uuid4()),
        )
    )
    return lucy


@pytest.fixture
def tom_answer_assessment_create_data(tom, applet_with_reviewable_activity) -> AssessmentAnswerCreate:
    activity_assessment_id = applet_with_reviewable_activity.activities[1].id
    return AssessmentAnswerCreate(
        answer="0x00",
        item_ids=[applet_with_reviewable_activity.activities[1].items[0].id],
        reviewer_public_key=f"{tom.id}",
        assessment_version_id=f"{activity_assessment_id}_{applet_with_reviewable_activity.version}",
    )


@pytest.fixture
async def olive_answer_on_applet_one(
    session: AsyncSession,
    applet_one_olive_subject: Subject,
    applet_one: AppletFull,
) -> AnswerSchema:
    answer_service = AnswerService(session, applet_one_olive_subject.user_id)
    return await answer_service.create_answer(
        AppletAnswerCreate(
            applet_id=applet_one.id,
            version=applet_one.version,
            submit_id=uuid.uuid4(),
            activity_id=applet_one.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet_one.activities[0].items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=applet_one_olive_subject.user_id,
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
            consent_to_share=False,
        )
    )


@pytest.fixture
async def olive_answer_and_create(
    session: AsyncSession,
    olive: User,
    tom: User,
    answer_create: AppletAnswerCreate,
) -> Tuple[AnswerSchema, AppletAnswerCreate]:
    await UserAppletAccessService(session, tom.id, answer_create.applet_id).add_role(olive.id, Role.RESPONDENT)
    subject = await SubjectsService(session, olive.id).get_by_user_and_applet(olive.id, answer_create.applet_id)
    if not subject:
        subject = await SubjectsService(session, olive.id).create(
            SubjectCreate(
                applet_id=answer_create.applet_id,
                first_name="Olive",
                last_name="Johnson",
                creator_id=tom.id,
                secret_user_id=olive.id,
            )
        )
    ans = await AnswerService(session, olive.id).create_answer(answer_create)
    return ans, answer_create


@pytest.fixture
async def olive_assigned_three_applets_one_answer(
    session: AsyncSession,
    olive: User,
    tom: User,
    applet: AppletFull,
    applet_one: AppletFull,
    applet_two: AppletFull,
    answer_create: AppletAnswerCreate,
) -> tuple[AnswerSchema, AppletAnswerCreate]:
    """Assign Olive to applet, applet_one, applet_two and submit one answer."""
    # Grant the respondent role on all three applets
    for app in (applet, applet_one, applet_two):
        await UserAppletAccessService(session, tom.id, app.id).add_role(olive.id, Role.RESPONDENT)
    # Ensure Olive’s subject on the applet that answer_create references
    subject = await SubjectsService(session, olive.id).get_by_user_and_applet(olive.id, answer_create.applet_id)
    if not subject:
        subject = await SubjectsService(session, olive.id).create(
            SubjectCreate(
                applet_id=answer_create.applet_id,
                first_name="Olive",
                last_name="Johnson",
                creator_id=tom.id,
                secret_user_id=olive.id,
            )
        )
    ans = await AnswerService(session, olive.id).create_answer(answer_create)
    return ans, answer_create


@pytest.fixture
async def olive_assigned_two_applets_different_versions(
    session: AsyncSession,
    tom: User,
    olive: User,
    applet_one: AppletFull,
    applet_two: AppletFull,
) -> list[AppletFull]:
    """
    Assign Olive to two existing applets (applet_one and applet_two) for the
    version-difference test. We rely on the versions already defined
    in those fixtures instead of creating new applets via AppletService.

    If the versions of these applets happen to be equal, the test will update one
    of them via the session in the test itself.
    """
    for app in (applet_one, applet_two):
        await UserAppletAccessService(session, tom.id, app.id).add_role(olive.id, Role.RESPONDENT)

    await session.commit()
    return [applet_one, applet_two]


@pytest.fixture
async def olive_assigned_applet_with_flow_three_answers(
    session: AsyncSession,
    olive: User,
    tom: User,
    applet_with_flow: AppletFull,
    answer_create_applet_with_flow: AppletAnswerCreate,
    in_progress_answer_create_applet_with_flow: AppletAnswerCreate,
    standalone_answer_create_applet_with_flow: AppletAnswerCreate,
) -> tuple[AnswerSchema, AppletAnswerCreate, AnswerSchema, AppletAnswerCreate, AnswerSchema, AppletAnswerCreate]:
    """
    Assign Olive to applet with flow with three answers.

    Answers for three cases:
    1. completed flow
    2. in-progress flow
    3. standalone activity
    """
    await UserAppletAccessService(session, tom.id, applet_with_flow.id).add_role(olive.id, Role.RESPONDENT)
    subject = await SubjectsService(session, olive.id).get_by_user_and_applet(olive.id, applet_with_flow.id)
    if not subject:
        subject = await SubjectsService(session, olive.id).create(
            SubjectCreate(
                applet_id=applet_with_flow.id,
                first_name="Olive",
                last_name="Johnson",
                creator_id=tom.id,
                secret_user_id=olive.id,
            )
        )

    answer_service = AnswerService(session, olive.id)
    ans_applet_with_flow = await answer_service.create_answer(answer_create_applet_with_flow)
    in_progress_ans_applet_with_flow = await answer_service.create_answer(in_progress_answer_create_applet_with_flow)
    standalone_ans_applet_with_flow = await answer_service.create_answer(standalone_answer_create_applet_with_flow)

    return (
        ans_applet_with_flow,
        answer_create_applet_with_flow,
        in_progress_ans_applet_with_flow,
        in_progress_answer_create_applet_with_flow,
        standalone_ans_applet_with_flow,
        standalone_answer_create_applet_with_flow,
    )


@pytest.fixture
async def tom_answer_item_for_applet(tom: User, applet: AppletFull, session: AsyncSession, tom_applet_subject):
    answer = await AnswersCRUD(session).create(
        AnswerSchema(
            applet_id=applet.id,
            version=applet.version,
            submit_id=uuid.uuid4(),
            client=dict(
                appId="mindlogger-mobile",
                appVersion="0.21.48",
            ),
            applet_history_id=f"{applet.id}_{applet.version}",
            activity_history_id=f"{applet.activities[0].id}_{applet.version}",
            respondent_id=tom.id,
            target_subject_id=tom_applet_subject.id,
            source_subject_id=tom_applet_subject.id,
        )
    )
    return dict(
        answer_id=answer.id,
        respondent_id=tom.id,
        answer=uuid.uuid4().hex,
        item_ids=[str(item.id) for item in applet.activities[0].items],
        start_datetime=datetime.datetime.now(datetime.UTC).replace(tzinfo=None),
        end_datetime=datetime.datetime.now(datetime.UTC).replace(tzinfo=None),
        is_assessment=False,
    )


@pytest.fixture
async def answer_shell_account_target(tom: User, applet: AppletFull, session: AsyncSession):
    shell_account = await SubjectsService(session, tom.id).create(
        SubjectCreate(
            applet_id=applet.id,
            creator_id=tom.id,
            first_name="first_name",
            last_name="last_name",
            secret_user_id=f"{uuid.uuid4()}",
            tag="Child",
        )
    )

    answer = await AnswerService(session, tom.id).create_answer(
        AppletAnswerCreate(
            applet_id=applet.id,
            version=applet.version,
            submit_id=uuid.uuid4(),
            activity_id=applet.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet.activities[0].items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=str(tom.id),
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
            target_subject_id=shell_account.id,
            source_subject_id=shell_account.id,
        )
    )

    tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet.id)
    assert tom_subject

    return dict(
        answer_id=answer.id,
        respondent_subject_id=tom_subject.id,
        respondent_subject_tag="Team",
        respondent_nickname=tom_subject.nickname,
        respondent_secret_user_id=tom_subject.secret_user_id,
        target_subject_id=shell_account.id,
        target_subject_tag="Child",
        target_nickname=shell_account.nickname,
        target_secret_user_id=shell_account.secret_user_id,
        source_subject_id=shell_account.id,
        source_subject_tag="Child",
        source_nickname=shell_account.nickname,
        source_secret_user_id=shell_account.secret_user_id,
        start_datetime=datetime.datetime.now(datetime.UTC),
        end_datetime=datetime.datetime.now(datetime.UTC),
    )


@pytest.fixture
async def tom_answer_on_reviewable_applet(
    session: AsyncSession, tom: User, applet_with_reviewable_activity: AppletFull
) -> AnswerSchema:
    answer_service = AnswerService(session, tom.id)
    return await answer_service.create_answer(
        AppletAnswerCreate(
            applet_id=applet_with_reviewable_activity.id,
            version=applet_with_reviewable_activity.version,
            submit_id=uuid.uuid4(),
            activity_id=applet_with_reviewable_activity.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet_with_reviewable_activity.activities[0].items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=str(tom.id),
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
            consent_to_share=False,
        )
    )


@pytest.fixture
async def lucy_answer_on_reviewable_applet(
    session: AsyncSession,
    lucy_manager_in_applet_with_reviewable_activity: User,
    applet_with_reviewable_activity: AppletFull,
) -> AnswerSchema:
    await UserAppletAccessService(
        session, lucy_manager_in_applet_with_reviewable_activity.id, applet_with_reviewable_activity.id
    ).add_role(lucy_manager_in_applet_with_reviewable_activity.id, Role.RESPONDENT)

    answer_service = AnswerService(session, lucy_manager_in_applet_with_reviewable_activity.id)
    return await answer_service.create_answer(
        AppletAnswerCreate(
            applet_id=applet_with_reviewable_activity.id,
            version=applet_with_reviewable_activity.version,
            submit_id=uuid.uuid4(),
            activity_id=applet_with_reviewable_activity.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet_with_reviewable_activity.activities[0].items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=str(lucy_manager_in_applet_with_reviewable_activity.id),
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
            consent_to_share=False,
        )
    )


@pytest.fixture
async def lucy_answer(session: AsyncSession, lucy: User, applet: AppletFull) -> AnswerSchema:
    answer_service = AnswerService(session, lucy.id)
    return await answer_service.create_answer(
        AppletAnswerCreate(
            applet_id=applet.id,
            version=applet.version,
            submit_id=uuid.uuid4(),
            activity_id=applet.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet.activities[0].items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=str(lucy.id),
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
        )
    )


@pytest.fixture
async def tom_answer_activity_flow(session: AsyncSession, tom: User, applet_with_flow: AppletFull) -> AnswerSchema:
    answer_service = AnswerService(session, tom.id)
    return await answer_service.create_answer(
        AppletAnswerCreate(
            applet_id=applet_with_flow.id,
            version=applet_with_flow.version,
            submit_id=uuid.uuid4(),
            flow_id=applet_with_flow.activity_flows[0].id,
            is_flow_completed=True,
            activity_id=applet_with_flow.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet_with_flow.activities[0].items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=str(tom.id),
                identifier="encrypted_identifier",
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
            consent_to_share=False,
        )
    )


@pytest.fixture
async def tom_answer_activity_flow_incomplete(
    session: AsyncSession, tom: User, applet_with_flow: AppletFull
) -> AnswerSchema:
    answer_service = AnswerService(session, tom.id)
    # Use flow[1] which has 3 activities and only submit the first one to create truly incomplete flow
    return await answer_service.create_answer(
        AppletAnswerCreate(
            applet_id=applet_with_flow.id,
            version=applet_with_flow.version,
            submit_id=uuid.uuid4(),
            flow_id=applet_with_flow.activity_flows[1].id,
            is_flow_completed=False,
            activity_id=applet_with_flow.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet_with_flow.activities[0].items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=str(tom.id),
                identifier="encrypted_identifier",
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
        )
    )


@pytest.fixture
def applet_with_flow_answer_create(applet_with_flow: AppletFull) -> list[AppletAnswerCreate]:
    submit_id = uuid.uuid4()
    answer_data = dict(
        applet_id=applet_with_flow.id,
        version=applet_with_flow.version,
        client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
    )
    answer_item_data = dict(
        start_time=datetime.datetime.now(datetime.UTC),
        end_time=datetime.datetime.now(datetime.UTC),
        user_public_key=str(uuid.uuid4()),
    )
    answers = [
        # flow#1 submission#1
        AppletAnswerCreate(
            submit_id=uuid.uuid4(),
            flow_id=applet_with_flow.activity_flows[0].id,
            is_flow_completed=True,
            activity_id=applet_with_flow.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet_with_flow.activities[0].items[0].id],
                identifier="encrypted_identifier",
                **answer_item_data,
            ),
            **answer_data,
            consent_to_share=False,
        ),
        # flow#2 submission#1 (flow[1] has 3 activities)
        AppletAnswerCreate(
            submit_id=submit_id,
            flow_id=applet_with_flow.activity_flows[1].id,
            is_flow_completed=False,
            activity_id=applet_with_flow.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet_with_flow.activities[0].items[0].id],
                identifier="encrypted_identifierf2a1",
                **answer_item_data,
            ),
            **answer_data,
            consent_to_share=False,
        ),
        AppletAnswerCreate(
            submit_id=submit_id,
            flow_id=applet_with_flow.activity_flows[1].id,
            is_flow_completed=False,
            activity_id=applet_with_flow.activities[1].id,
            answer=ItemAnswerCreate(item_ids=[applet_with_flow.activities[1].items[0].id], **answer_item_data),
            **answer_data,
            consent_to_share=False,
        ),
        AppletAnswerCreate(
            submit_id=submit_id,
            flow_id=applet_with_flow.activity_flows[1].id,
            is_flow_completed=True,
            activity_id=applet_with_flow.activities[2].id,
            answer=ItemAnswerCreate(item_ids=[applet_with_flow.activities[2].items[0].id], **answer_item_data),
            **answer_data,
            consent_to_share=False,
        ),
        # flow#1 submission#2
        AppletAnswerCreate(
            submit_id=uuid.uuid4(),
            flow_id=applet_with_flow.activity_flows[0].id,
            is_flow_completed=True,
            activity_id=applet_with_flow.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet_with_flow.activities[0].items[0].id],
                identifier="encrypted_identifierf1a2",
                **answer_item_data,
            ),
            **answer_data,
            consent_to_share=False,
        ),
    ]
    return answers


@pytest.fixture
async def tom_answer_activity_flow_multiple(
    session: AsyncSession, tom: User, applet_with_flow_answer_create
) -> list[AnswerSchema]:
    answer_service = AnswerService(session, tom.id)
    answers = []
    for _answer in applet_with_flow_answer_create:
        answer = await answer_service.create_answer(_answer)
        answers.append(answer)

    return answers


@pytest.fixture
async def tom_answer_activity_no_flow(session: AsyncSession, tom: User, applet_with_flow: AppletFull) -> AnswerSchema:
    answer_service = AnswerService(session, tom.id)
    return await answer_service.create_answer(
        AppletAnswerCreate(
            applet_id=applet_with_flow.id,
            version=applet_with_flow.version,
            submit_id=uuid.uuid4(),
            is_flow_completed=True,
            activity_id=applet_with_flow.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet_with_flow.activities[0].items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=str(tom.id),
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
            consent_to_share=False,
        )
    )


@pytest.fixture
async def tom_review_answer(
    session: AsyncSession,
    tom: User,
    applet_with_reviewable_activity: AppletFull,
    tom_answer_on_reviewable_applet: AnswerSchema,
):
    applet_id = applet_with_reviewable_activity.id
    activity_assessment_id = applet_with_reviewable_activity.activities[1].id
    assessment = AssessmentAnswerCreate(
        answer=uuid.uuid4().hex,
        item_ids=[applet_with_reviewable_activity.activities[1].items[0].id],
        reviewer_public_key=f"{tom.id}",
        assessment_version_id=f"{activity_assessment_id}_{applet_with_reviewable_activity.version}",
    )
    await AnswerService(session, tom.id).create_assessment_answer(
        applet_id, tom_answer_on_reviewable_applet.id, assessment
    )


@pytest.fixture
async def bob_review_answer(
    session: AsyncSession,
    bob: User,
    applet_with_reviewable_activity: AppletFull,
    tom_answer_on_reviewable_applet: AnswerSchema,
):
    applet_id = applet_with_reviewable_activity.id
    activity_assessment_id = applet_with_reviewable_activity.activities[1].id
    assessment = AssessmentAnswerCreate(
        answer=uuid.uuid4().hex,
        item_ids=[applet_with_reviewable_activity.activities[1].items[0].id],
        reviewer_public_key=f"{bob.id}",
        assessment_version_id=f"{activity_assessment_id}_{applet_with_reviewable_activity.version}",
    )
    await AnswerService(session, bob.id).create_assessment_answer(
        applet_id, tom_answer_on_reviewable_applet.id, assessment
    )


@pytest.fixture
async def lucy_review_answer(
    session: AsyncSession,
    lucy: User,
    applet_with_reviewable_activity: AppletFull,
    tom_answer_on_reviewable_applet: AnswerSchema,
):
    applet_id = applet_with_reviewable_activity.id
    activity_assessment_id = applet_with_reviewable_activity.activities[1].id
    assessment = AssessmentAnswerCreate(
        answer=uuid.uuid4().hex,
        item_ids=[applet_with_reviewable_activity.activities[1].items[0].id],
        reviewer_public_key=f"{lucy.id}",
        assessment_version_id=f"{activity_assessment_id}_{applet_with_reviewable_activity.version}",
    )
    await AnswerService(session, lucy.id).create_assessment_answer(
        applet_id, tom_answer_on_reviewable_applet.id, assessment
    )


@pytest.fixture
async def tom_answer_on_applet_with_alert(
    mock_kiq_report: AsyncMock,
    tom: User,
    answer_with_alert_create: AppletAnswerCreate,
    tom_applet_subject: Subject,
    redis: RedisCacheTest,
    session: AsyncSession,
) -> AnswerSchema:
    return await AnswerService(session, tom.id).create_answer(answer_with_alert_create)


@pytest.fixture
async def tom_answer(tom: User, session: AsyncSession, answer_create: AppletAnswerCreate) -> AnswerSchema:
    return await AnswerService(session, tom.id).create_answer(answer_create)


@pytest.fixture
async def submission_assessment_answer(
    tom: User,
    session: AsyncSession,
    assessment_submission_create: AssessmentAnswerCreate,
    applet_with_reviewable_flow: AppletFull,
) -> AnswerItemSchema | None:
    service = AnswerService(session, tom.id, session)
    assert assessment_submission_create.reviewed_flow_submit_id
    answer = await service.get_submission_last_answer(assessment_submission_create.reviewed_flow_submit_id)
    assert answer
    submission_id = assessment_submission_create.reviewed_flow_submit_id
    answer_service = AnswerService(session, tom.id)
    await answer_service.create_assessment_answer(
        applet_with_reviewable_flow.id, answer.id, assessment_submission_create, submission_id
    )
    return await AnswerItemsCRUD(session).get_assessment(answer.id, tom.id)


@pytest.fixture
async def submission_answer(
    client: TestClient,
    tom: User,
    answers_reviewable_submission: list[AnswerSchema],
):
    return next(filter(lambda a: a.is_flow_completed, answers_reviewable_submission))


@pytest.fixture
async def tom_applet_with_flow_subject(
    session: AsyncSession, tom: User, applet_with_flow: AppletFull
) -> Subject | None:
    return await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_with_flow.id)


@pytest.fixture
async def tom_answer_activity_flow_not_completed(
    session: AsyncSession, tom: User, applet_with_flow: AppletFull
) -> AnswerSchema:
    answer_service = AnswerService(session, tom.id)
    return await answer_service.create_answer(
        AppletAnswerCreate(
            applet_id=applet_with_flow.id,
            version=applet_with_flow.version,
            submit_id=uuid.uuid4(),
            flow_id=applet_with_flow.activity_flows[1].id,
            is_flow_completed=False,
            activity_id=applet_with_flow.activities[0].id,
            answer=ItemAnswerCreate(
                item_ids=[applet_with_flow.activities[0].items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=str(tom.id),
                identifier="encrypted_identifier",
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
            consent_to_share=False,
        )
    )


@pytest.fixture
async def applet__with_deleted_activities_and_answers(
    session: AsyncSession, tom: User, applet__with_ordered_activities: AppletFull
):
    data = AppletUpdate(**applet__with_ordered_activities.model_dump())
    applet_service = AppletService(session, tom.id)
    answer_service = AnswerService(session, tom.id)
    applet_id = applet__with_ordered_activities.id
    version = applet__with_ordered_activities.version
    for activity in applet__with_ordered_activities.activities:
        create_data = AppletAnswerCreate(
            applet_id=applet_id,
            version=version,
            submit_id=uuid.uuid4(),
            activity_id=activity.id,
            answer=ItemAnswerCreate(
                item_ids=[activity.items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=str(tom.id),
                identifier="encrypted_identifier",
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
        )
        await answer_service.create_answer(create_data)
    # delete first two activities
    data.activities = [ActivityUpdate(**a.model_dump()) for a in applet__with_ordered_activities.activities[2:]]
    return await applet_service.update(applet_id, data)


@pytest.fixture
async def applet__with_deleted_and_order(
    session: AsyncSession, tom: User, applet_with_flow: AppletFull
) -> Tuple[AppletFull, list[uuid.UUID]]:
    applet_service = AppletService(session, tom.id)
    answer_service = AnswerService(session, tom.id)
    applet_id = applet_with_flow.id
    version = applet_with_flow.version
    flows = applet_with_flow.activity_flows.copy()
    for flow_item in applet_with_flow.activity_flows[0].items:
        activity = next(filter(lambda x: x.id == flow_item.activity_id, applet_with_flow.activities))
        create_data = AppletAnswerCreate(
            applet_id=applet_id,
            version=version,
            submit_id=uuid.uuid4(),
            activity_id=activity.id,
            flow_id=applet_with_flow.activity_flows[0].id,
            is_flow_completed=True,
            answer=ItemAnswerCreate(
                item_ids=[activity.items[0].id],
                start_time=datetime.datetime.now(datetime.UTC),
                end_time=datetime.datetime.now(datetime.UTC),
                user_public_key=str(tom.id),
                identifier="encrypted_identifier",
            ),
            client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
        )
        await answer_service.create_answer(create_data)
    applet_with_flow.activity_flows = [applet_with_flow.activity_flows[1]]
    data = applet_with_flow.model_dump()
    for i in range(len(data["activity_flows"])):
        activity_flow = data["activity_flows"][i]
        for j in range(len(activity_flow["items"])):
            activity_flow["items"][j]["activity_key"] = data["activities"][j]["key"]
    data_update = AppletUpdate(**data)
    return await applet_service.update(applet_id, data_update), [flows[1].id, flows[0].id]


@pytest.fixture
async def applet_one_lucy_subject(session: AsyncSession, applet_one: AppletFull, tom: User, lucy: User) -> Subject:
    return await SubjectsService(session, tom.id).create(
        SubjectCreate(
            applet_id=applet_one.id,
            creator_id=lucy.id,
            first_name="Shell",
            last_name="Account",
            nickname="shell-account-lucy-0",
            secret_user_id=f"{uuid.uuid4()}",
        )
    )


@pytest.fixture
async def applet_one_user_subject(session: AsyncSession, applet_one: AppletFull, tom: User, user: User) -> Subject:
    return await SubjectsService(session, tom.id).create(
        SubjectCreate(
            applet_id=applet_one.id,
            creator_id=user.id,
            first_name="Shell",
            last_name="Account",
            nickname="shell-account-user-0",
            secret_user_id=f"{uuid.uuid4()}",
        )
    )


@pytest.fixture
async def applet_default_events(session: AsyncSession, applet: AppletFull) -> list[PublicEvent]:
    srv = ScheduleService(session)
    events = await srv.get_all_schedules(applet_id=applet.id)
    return events


@pytest.fixture
async def applet_with_flow_default_events(session: AsyncSession, applet_with_flow: AppletFull) -> list[PublicEvent]:
    srv = ScheduleService(session)
    events = await srv.get_all_schedules(applet_id=applet_with_flow.id)
    return events


@pytest.fixture
def device_create_data() -> UserDeviceCreate:
    return UserDeviceCreate(os=AppInfoOS(name="os1", version="1.0.0"), app_version="51.0.0", device_id="device_id")


@pytest.mark.usefixtures("mock_kiq_report")
class TestAnswerActivityItems(BaseTest):
    fixtures = [
        "apps/workspaces/fixtures/workspaces.json",
    ]

    login_url = "/auth/login"
    answer_url = "/answers"
    public_answer_url = "/public/answers"

    review_activities_url = "/answers/applet/{applet_id}/review/activities"
    review_flows_url = "/answers/applet/{applet_id}/review/flows"

    summary_activities_url = "/answers/applet/{applet_id}/summary/activities"
    summary_activity_flows_url = "/answers/applet/{applet_id}/summary/flows"
    activity_identifiers_url = f"{summary_activities_url}/{{activity_id}}/identifiers"
    flow_identifiers_url = "/answers/applet/{applet_id}/flows/{flow_id}/identifiers"
    activity_versions_url = f"{summary_activities_url}/{{activity_id}}/versions"
    flow_versions_url = "/answers/applet/{applet_id}/flows/{flow_id}/versions"

    activity_answers_url = "/answers/applet/{applet_id}/activities/{activity_id}/answers"
    flow_submissions_url = "/answers/applet/{applet_id}/flows/{flow_id}/submissions"
    applet_answers_completions_url = "/answers/applet/{applet_id}/completions"
    applets_answers_completions_url = "/answers/applet/completions"
    applet_submissions_list_url = "/answers/applet/{applet_id}/submissions"
    applet_answers_export_url = "/answers/applet/{applet_id}/data"
    applet_answers_completions_url = "/answers/applet/{applet_id}/completions"
    applets_answers_completions_url = "/answers/applet/completions"
    applet_submit_dates_url = "/answers/applet/{applet_id}/dates"

    activity_answer_url = "/answers/applet/{applet_id}/activities/{activity_id}/answers/{answer_id}"
    flow_submission_url = f"{flow_submissions_url}/{{submit_id}}"
    assessment_answers_url = "/answers/applet/{applet_id}/answers/{answer_id}/assessment"

    assessment_submissions_url = "/answers/applet/{applet_id}/submissions/{submission_id}/assessments"
    assessment_submissions_retrieve_url = "/answers/applet/{applet_id}/submissions/{submission_id}/assessments"
    assessment_submission_delete_url = (
        "/answers/applet/{applet_id}/submissions/{submission_id}/assessments/{assessment_id}"
    )
    submission_reviews_url = "/answers/applet/{applet_id}/submissions/{submission_id}/reviews"

    answer_reviews_url = "/answers/applet/{applet_id}/answers/{answer_id}/reviews"
    answer_notes_url = "/answers/applet/{applet_id}/answers/{answer_id}/activities/{activity_id}/notes"
    answer_note_detail_url = "/answers/applet/{applet_id}/answers/{answer_id}/activities/{activity_id}/notes/{note_id}"
    submission_notes_url = "/answers/applet/{applet_id}/submissions/{submission_id}/flows/{flow_id}/notes"
    submission_note_detail_url = (
        "/answers/applet/{applet_id}/submissions/{submission_id}/flows/{flow_id}/notes/{note_id}"
    )
    latest_activity_report_url = (
        "/answers/applet/{applet_id}/activities/{activity_id}/subjects/{subject_id}/latest_report"
    )
    latest_flow_report_url = "/answers/applet/{applet_id}/flows/{flow_id}/subjects/{subject_id}/latest_report"
    check_existence_url = "/answers/check-existence"
    assessment_delete_url = "/answers/applet/{applet_id}/answers/{answer_id}/assessment/{assessment_id}"
    multiinformat_assessment_validate_url = "/answers/applet/{applet_id}/multiinformant-assessment/validate"

    applet_ehr_answers_export_url = "/answers/applet/{applet_id}/ehr-data"

    async def test_answer_activity_items_create_alert_for_respondent(
        self,
        mock_kiq_report: AsyncMock,
        tom: User,
        answer_with_alert_create: AppletAnswerCreate,
        tom_applet_subject: Subject,
        redis: RedisCacheTest,
        mailbox: TestMail,
        client: TestClient,
    ) -> None:
        client.login(tom)
        response = await client.post(self.answer_url, data=answer_with_alert_create)
        assert response.status_code == http.HTTPStatus.CREATED, response.json()

        mock_kiq_report.assert_awaited_once()

        published_values = await redis.get(f"channel_{tom.id}")
        published_values = published_values or []
        assert len(published_values) == 1
        assert len(redis._storage) == 1
        assert len(mailbox.mails) == 1
        assert mailbox.mails[0].subject == "Response alert"

    async def test_answer_activity_answer_dates_for_respondent(
        self,
        client: TestClient,
        tom: User,
        answer_with_alert_create: AppletAnswerCreate,
        tom_answer_on_applet_with_alert: AnswerSchema,
        tom_applet_subject: Subject,
    ):
        client.login(tom)
        response = await client.get(
            self.review_activities_url.format(applet_id=str(answer_with_alert_create.applet_id)),
            dict(
                targetSubjectId=tom_applet_subject.id,
                createdDate=datetime.datetime.now(datetime.UTC).date(),
            ),
        )
        assert response.status_code == http.HTTPStatus.OK, response.json()
        assert response.json()["count"] == 1
        assert len(response.json()["result"][0]["answerDates"]) == 1

        answer_id = response.json()["result"][0]["answerDates"][0]["answerId"]
        response = await client.get(
            self.assessment_answers_url.format(
                applet_id=str(answer_with_alert_create.applet_id),
                answer_id=answer_id,
            )
        )
        assert response.status_code == http.HTTPStatus.OK, response.json()

    async def test_answer_activity_with_input_subject(
        self,
        client: TestClient,
        tom: User,
        answer_create_applet_one: AppletAnswerCreate,
        applet_one: AppletFull,
        applet_one_lucy_subject: Subject,
        applet_one_user_subject: Subject,
    ):
        client.login(tom)
        data = answer_create_applet_one.model_copy(deep=True)
        data.input_subject_id = applet_one_lucy_subject.id
        data.target_subject_id = applet_one_user_subject.id
        data.source_subject_id = applet_one_user_subject.id

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED
        # TODO: check the response
        #  (there is no endpoint returning target_subject_id, source_subject_id, input_subject_id for an answer)

    async def test_create_answer__wrong_applet_version(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
    ):
        client.login(tom)
        data = answer_create.model_copy(deep=True)
        data.version = "0.0.0"
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.BAD_REQUEST
        assert response.json()["result"][0]["message"] == InvalidVersionError.message

    async def test_create_activity_answer__with_device_id_and_event_history_id(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
        applet_default_events,
        device_create_data,
    ):
        client.login(tom)

        response = await client.get(
            url="/users/me/respondent/current_events",
            headers={
                "Device-Id": device_create_data.device_id,
                "OS-Name": device_create_data.os.name,
                "OS-Version": device_create_data.os.version,
                "App-Version": device_create_data.app_version,
            },
        )

        assert response.status_code == http.HTTPStatus.OK

        data = answer_create.model_copy(deep=True)
        event = next((event for event in applet_default_events if event.activity_id == answer_create.activity_id), None)
        assert event
        data.event_history_id = f"{event.id}_{event.version}"
        response = await client.post(self.answer_url, data=data, headers={"Device-Id": device_create_data.device_id})

        assert response.status_code == http.HTTPStatus.CREATED

    async def test_create_flow_answer__with_device_id_and_event_history_id(
        self,
        client: TestClient,
        tom: User,
        answer_create_applet_with_flow: AppletAnswerCreate,
        applet_with_flow_default_events,
        device_create_data,
    ):
        client.login(tom)

        response = await client.get(
            url="/users/me/respondent/current_events",
            headers={
                "Device-Id": device_create_data.device_id,
                "OS-Name": device_create_data.os.name,
                "OS-Version": device_create_data.os.version,
                "App-Version": device_create_data.app_version,
            },
        )

        assert response.status_code == http.HTTPStatus.OK

        data = answer_create_applet_with_flow.model_copy(deep=True)
        event = next(
            (
                event
                for event in applet_with_flow_default_events
                if event.flow_id == answer_create_applet_with_flow.flow_id
            ),
            None,
        )
        assert event
        data.event_history_id = f"{event.id}_{event.version}"
        response = await client.post(self.answer_url, data=data, headers={"Device-Id": device_create_data.device_id})

        assert response.status_code == http.HTTPStatus.CREATED

    async def test_create_answer_with_wrong_event_history_id(
        self, client: TestClient, tom: User, answer_create: AppletAnswerCreate
    ):
        client.login(tom)
        data = answer_create.model_copy(deep=True)
        data.event_history_id = str(uuid.uuid4())
        response = await client.post(self.answer_url, data=data)

        # The validation on the event history ID has been removed
        assert response.status_code == http.HTTPStatus.CREATED

    async def test_create_answer_with_wrong_device_id(
        self, client: TestClient, tom: User, answer_create: AppletAnswerCreate, applet_default_events
    ):
        client.login(tom)
        data = answer_create.model_copy(deep=True)
        event = next((event for event in applet_default_events if event.activity_id == answer_create.activity_id), None)
        assert event
        data.event_history_id = f"{event.id}_{event.version}"
        response = await client.post(self.answer_url, data=data, headers={"Device-Id": "wrong_device_id"})

        # The validation on the device ID has been removed
        assert response.status_code == http.HTTPStatus.CREATED

    async def test_create_activity_answers__submit_duplicate(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
    ):
        client.login(tom)
        data = answer_create.model_copy(deep=True)
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.BAD_REQUEST

        data.submit_id = uuid.uuid4()
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

    async def test_create_activity_answer_flow_answer__submit_duplicate(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
        applet_with_flow: AppletFull,
    ):
        client.login(tom)
        data: AppletAnswerCreate = answer_create.model_copy(deep=True)
        data.submit_id = uuid.uuid4()
        data.applet_id = applet_with_flow.id
        data.activity_id = applet_with_flow.activities[0].id
        data.flow_id = None

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        data.flow_id = applet_with_flow.activity_flows[0].id
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.BAD_REQUEST

        data.submit_id = uuid.uuid4()
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

    async def test_create_flow_answer__submit_duplicate(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
        applet_with_flow: AppletFull,
    ):
        client.login(tom)
        data: AppletAnswerCreate = answer_create.model_copy(deep=True)
        data.submit_id = uuid.uuid4()
        data.applet_id = applet_with_flow.id
        data.flow_id = applet_with_flow.activity_flows[0].id
        data.activity_id = applet_with_flow.activity_flows[0].items[0].activity_id

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.BAD_REQUEST

    async def test_create_flow_answer__submit_autocomplete(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
        applet_with_flow: AppletFull,
    ):
        client.login(tom)
        data: AppletAnswerCreate = answer_create.model_copy(deep=True)
        data.submit_id = uuid.uuid4()
        data.applet_id = applet_with_flow.id
        data.flow_id = applet_with_flow.activity_flows[1].id
        data.activity_id = applet_with_flow.activity_flows[1].items[0].activity_id

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        data.activity_id = applet_with_flow.activity_flows[1].items[2].activity_id
        data.is_flow_completed = True
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.BAD_REQUEST

    async def test_create_flow_duplicate_activities_answer__submit(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
        applet_with_flow_duplicated_activities: AppletFull,
    ):
        client.login(tom)
        data: AppletAnswerCreate = answer_create.model_copy(deep=True)
        data.submit_id = uuid.uuid4()
        data.applet_id = applet_with_flow_duplicated_activities.id
        data.flow_id = applet_with_flow_duplicated_activities.activity_flows[0].id
        data.activity_id = applet_with_flow_duplicated_activities.activity_flows[0].items[0].activity_id

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        data.activity_id = applet_with_flow_duplicated_activities.activity_flows[0].items[1].activity_id
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

    async def test_create_flow_answer__correct_order(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
        applet_with_flow: AppletFull,
    ):
        client.login(tom)
        data: AppletAnswerCreate = answer_create.model_copy(deep=True)
        data.submit_id = uuid.uuid4()
        data.applet_id = applet_with_flow.id
        data.flow_id = applet_with_flow.activity_flows[1].id
        data.activity_id = applet_with_flow.activity_flows[1].items[0].activity_id

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        data.activity_id = applet_with_flow.activity_flows[1].items[1].activity_id

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

    async def test_create_flow_answer__wrong_order(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
        applet_with_flow: AppletFull,
    ):
        client.login(tom)
        data: AppletAnswerCreate = answer_create.model_copy(deep=True)
        data.submit_id = uuid.uuid4()
        data.applet_id = applet_with_flow.id
        data.flow_id = applet_with_flow.activity_flows[1].id
        data.activity_id = applet_with_flow.activity_flows[1].items[1].activity_id

        # With our out-of-order fix, submitting the second activity first is now allowed
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        # Submit first activity with same submit_id
        data.activity_id = applet_with_flow.activity_flows[1].items[0].activity_id
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        # Submit third activity to complete the flow (flow[1] has 3 activities)
        data.activity_id = applet_with_flow.activity_flows[1].items[2].activity_id
        data.is_flow_completed = True
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        # Now trying to submit any activity with the SAME submit_id should fail (flow already complete)
        # Keep the same submit_id to test duplicate submission
        data.activity_id = applet_with_flow.activity_flows[1].items[0].activity_id
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.BAD_REQUEST

    @pytest.mark.asyncio
    async def test_answer_activity_with_ehr_ingestion(
        self,
        client: TestClient,
        tom: User,
        answer_create_applet_one: AppletAnswerCreate,
        applet_one: AppletFull,
        applet_one_lucy_subject: Subject,
        applet_one_user_subject: Subject,
    ):
        client.login(tom)
        data = answer_create_applet_one.model_copy(deep=True)
        data.allowed_ehr_ingest = True

        with patch("apps.answers.service.AnswerService.trigger_ehr_ingestion") as trigger_ehr_ingestion_mock:
            response = await client.post(self.answer_url, data=data)
            assert response.status_code == http.HTTPStatus.CREATED

            trigger_ehr_ingestion_mock.assert_called()

    @pytest.mark.usefixtures("mock_report_server_response", "answer")
    async def test_get_latest_summary(
        self, client: TestClient, tom: User, applet: AppletFull, tom_applet_subject: Subject
    ):
        client.login(tom)

        response = await client.post(
            self.latest_activity_report_url.format(
                applet_id=str(applet.id),
                activity_id=str(applet.activities[0].id),
                subject_id=str(tom_applet_subject.id),
            ),
        )
        assert response.status_code == http.HTTPStatus.OK
        assert response.content == b"pdf body"

    async def test_public_answer_activity_items_create_for_respondent(
        self, client: TestClient, answer_create_public_applet: AppletAnswerCreate
    ):
        response = await client.post(self.public_answer_url, data=answer_create_public_applet)
        assert response.status_code == http.HTTPStatus.CREATED

    async def test_answer_skippable_activity_items_create_for_respondent(
        self, client: TestClient, tom: User, answer_create: AppletAnswerCreate, applet: AppletFull
    ):
        client.login(tom)

        response = await client.post(self.answer_url, data=answer_create)

        assert response.status_code == http.HTTPStatus.CREATED, response.json()

        response = await client.get(
            self.applet_submit_dates_url.format(applet_id=str(applet.id)),
            dict(
                respondentId=tom.id,
                fromDate=datetime.date.today() - datetime.timedelta(days=10),
                toDate=datetime.date.today() + datetime.timedelta(days=10),
            ),
        )
        assert response.status_code == http.HTTPStatus.OK
        assert len(response.json()["result"]["dates"]) == 1

    async def test_list_submit_dates(
        self, client: TestClient, tom: User, answer_create: AppletAnswerCreate, applet: AppletFull
    ):
        client.login(tom)

        response = await client.post(self.answer_url, data=answer_create)
        assert response.status_code == http.HTTPStatus.CREATED

        response = await client.get(
            self.applet_submit_dates_url.format(applet_id=str(applet.id)),
            dict(
                respondentId=tom.id,
                fromDate=datetime.date.today() - datetime.timedelta(days=10),
                toDate=datetime.date.today() + datetime.timedelta(days=10),
            ),
        )
        assert response.status_code == http.HTTPStatus.OK
        assert len(response.json()["result"]["dates"]) == 1

    async def test_list_submit_dates_with_activity_id(
        self, client: TestClient, tom: User, answer_create: AppletAnswerCreate, applet: AppletFull
    ):
        client.login(tom)

        response = await client.post(self.answer_url, data=answer_create)
        assert response.status_code == http.HTTPStatus.CREATED

        response = await client.get(
            self.applet_submit_dates_url.format(applet_id=str(applet.id)),
            dict(
                respondentId=tom.id,
                fromDate=datetime.date.today() - datetime.timedelta(days=10),
                toDate=datetime.date.today() + datetime.timedelta(days=10),
                activityOrFlowId=applet.activities[0].id,
            ),
        )
        assert response.status_code == http.HTTPStatus.OK
        assert len(response.json()["result"]["dates"]) == 1

    async def test_list_submit_dates_with_flow_id(
        self, client: TestClient, tom: User, answer_create: AppletAnswerCreate, applet_with_flow: AppletFull
    ):
        client.login(tom)

        data = answer_create.model_copy(deep=True)
        data.applet_id = applet_with_flow.id
        data.flow_id = applet_with_flow.activity_flows[0].id
        data.activity_id = applet_with_flow.activities[0].id

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        response = await client.get(
            self.applet_submit_dates_url.format(applet_id=str(applet_with_flow.id)),
            dict(
                respondentId=tom.id,
                fromDate=datetime.date.today() - datetime.timedelta(days=10),
                toDate=datetime.date.today() + datetime.timedelta(days=10),
                activityOrFlowId=applet_with_flow.activity_flows[0].id,
            ),
        )
        assert response.status_code == http.HTTPStatus.OK
        assert len(response.json()["result"]["dates"]) == 1

    async def test_list_submit_dates_with_activity_id_from_flow(
        self, client: TestClient, tom: User, answer_create: AppletAnswerCreate, applet_with_flow: AppletFull
    ):
        client.login(tom)

        data = answer_create.model_copy(deep=True)
        data.applet_id = applet_with_flow.id
        data.flow_id = applet_with_flow.activity_flows[0].id
        data.activity_id = applet_with_flow.activities[0].id

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        response = await client.get(
            self.applet_submit_dates_url.format(applet_id=str(applet_with_flow.id)),
            dict(
                respondentId=tom.id,
                fromDate=datetime.date.today() - datetime.timedelta(days=10),
                toDate=datetime.date.today() + datetime.timedelta(days=10),
                activityOrFlowId=applet_with_flow.activities[0].id,
            ),
        )
        assert response.status_code == http.HTTPStatus.OK
        assert len(response.json()["result"]["dates"]) == 1

    async def test_answer_flow_items_create_for_respondent(
        self, client: TestClient, tom: User, answer_create: AppletAnswerCreate
    ):
        client.login(tom)

        response = await client.post(self.answer_url, data=answer_create)

        assert response.status_code == http.HTTPStatus.CREATED

    async def test_answer_get_export_data__answer_from_manager(
        self,
        client: TestClient,
        tom: User,
        lucy: User,
        answer_create: AppletAnswerCreate,
        applet_one_lucy_manager: AppletFull,
        applet_one_lucy_respondent: AppletFull,
    ):
        client.login(lucy)
        data = answer_create.model_copy(deep=True)
        data.applet_id = applet_one_lucy_manager.id
        data.version = applet_one_lucy_manager.version
        data.activity_id = applet_one_lucy_manager.activities[0].id
        data.flow_id = None
        data.answer.item_ids = [i.id for i in applet_one_lucy_manager.activities[0].items]
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        client.login(tom)
        response = await client.get(
            self.applet_answers_export_url.format(applet_id=str(applet_one_lucy_manager.id)),
        )
        assert response.status_code == http.HTTPStatus.OK
        assert re.match(
            r"\[admin account\] \([0-9a-f]{8}\-[0-9a-f]{4}\-4[0-9a-f]{3}\-[89ab][0-9a-f]{3}\-[0-9a-f]{12}\)",
            response.json()["result"]["answers"][0]["respondentSecretId"],
        )

    async def test_answer_activity_items_create_temporary_relation_success(
        self,
        tom: User,
        answer_create_applet_one: AppletAnswerCreate,
        client: TestClient,
        session: AsyncSession,
        sam: User,
        applet_one: AppletFull,
        applet_one_sam_respondent,
        applet_one_sam_subject,
    ) -> None:
        client.login(tom)
        subject_service = SubjectsService(session, tom.id)

        data = answer_create_applet_one.model_copy(deep=True)

        client.login(sam)
        subject_service = SubjectsService(session, sam.id)
        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        # create a relation between respondent and source
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=source_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() + datetime.timedelta(days=1)).isoformat(),
            },
        )
        # create a relation between respondent and target
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=target_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() + datetime.timedelta(days=1)).isoformat(),
            },
        )

        data.source_subject_id = source_subject.id
        data.target_subject_id = target_subject.id
        data.input_subject_id = applet_one_sam_subject.id

        # before posting the request, make sure that there are temporary relations
        assert subject_service.get_relation(applet_one_sam_subject.id, source_subject.id)
        assert subject_service.get_relation(applet_one_sam_subject.id, target_subject.id)

        response = await client.post(self.answer_url, data=data)

        assert response.status_code == http.HTTPStatus.CREATED, response.json()

        # after submitting make sure that the relations have been deleted
        assert not await subject_service.get_relation(applet_one_sam_subject.id, source_subject.id)
        assert not await subject_service.get_relation(applet_one_sam_subject.id, target_subject.id)

    async def test_answer_activity_items_relation_equal_other_when_relation_is_temp(
        self,
        tom: User,
        answer_create_applet_one: AppletAnswerCreate,
        client: TestClient,
        session: AsyncSession,
        sam: User,
        applet_one: AppletFull,
        applet_one_sam_respondent,
        applet_one_sam_subject,
    ) -> None:
        client.login(tom)
        subject_service = SubjectsService(session, tom.id)

        data = answer_create_applet_one.model_copy(deep=True)

        client.login(sam)
        subject_service = SubjectsService(session, sam.id)
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=target_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() + datetime.timedelta(days=1)).isoformat(),
            },
        )

        data.source_subject_id = applet_one_sam_subject.id
        data.target_subject_id = target_subject.id
        data.input_subject_id = applet_one_sam_subject.id

        response = await client.post(self.answer_url, data=data)

        assert response.status_code == http.HTTPStatus.CREATED, response.json()

        answers, _ = await AnswersCRUD(session).get_applet_answers(applet_id=applet_one.id, page=1, limit=5)

        assert answers[0].relation == Relation.other

    async def test_answer_activity_items_relation_equal_other_when_relation_is_permanent(
        self,
        tom: User,
        answer_create_applet_one: AppletAnswerCreate,
        client: TestClient,
        session: AsyncSession,
        sam: User,
        applet_one: AppletFull,
        applet_one_sam_respondent,
        applet_one_sam_subject,
    ) -> None:
        client.login(tom)
        subject_service = SubjectsService(session, tom.id)

        data = answer_create_applet_one.model_copy(deep=True)

        client.login(sam)
        subject_service = SubjectsService(session, sam.id)
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        await subject_service.create_relation(
            relation="father",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=target_subject.id,
        )

        data.source_subject_id = applet_one_sam_subject.id
        data.target_subject_id = target_subject.id
        data.input_subject_id = applet_one_sam_subject.id

        response = await client.post(self.answer_url, data=data)

        assert response.status_code == http.HTTPStatus.CREATED, response.json()

        answers, _ = await AnswersCRUD(session).get_applet_answers(applet_id=applet_one.id, page=1, limit=5)

        assert answers[0].relation == "father"

    async def test_answer_activity_items_create_permanent_relation_success(
        self,
        tom: User,
        answer_create_applet_one: AppletAnswerCreate,
        client: TestClient,
        session: AsyncSession,
        sam: User,
        applet_one: AppletFull,
        applet_one_sam_respondent,
        applet_one_sam_subject,
    ) -> None:
        client.login(tom)
        subject_service = SubjectsService(session, tom.id)

        data = answer_create_applet_one.model_copy(deep=True)

        client.login(sam)
        subject_service = SubjectsService(session, sam.id)
        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        # create a relation between respondent and source
        await subject_service.create_relation(
            relation="parent", source_subject_id=applet_one_sam_subject.id, subject_id=source_subject.id
        )
        # create a relation between respondent and target
        await subject_service.create_relation(
            relation="parent", source_subject_id=applet_one_sam_subject.id, subject_id=target_subject.id
        )

        data.source_subject_id = source_subject.id
        data.target_subject_id = target_subject.id
        data.input_subject_id = applet_one_sam_subject.id

        # before posting the request, make sure that there are temporary relations
        assert await subject_service.get_relation(applet_one_sam_subject.id, source_subject.id)
        assert await subject_service.get_relation(applet_one_sam_subject.id, target_subject.id)

        response = await client.post(self.answer_url, data=data)

        assert response.status_code == http.HTTPStatus.CREATED, response.json()

        # after submitting make sure that the relations have not been deleted
        assert await subject_service.get_relation(applet_one_sam_subject.id, source_subject.id)
        assert await subject_service.get_relation(applet_one_sam_subject.id, target_subject.id)

    async def test_answer_activity_items_create_expired_temporary_relation_fail(
        self,
        tom: User,
        answer_create_applet_one: AppletAnswerCreate,
        client: TestClient,
        session: AsyncSession,
        sam: User,
        applet_one: AppletFull,
        applet_one_sam_respondent,
        applet_one_sam_subject,
    ) -> None:
        client.login(tom)
        subject_service = SubjectsService(session, tom.id)

        data = answer_create_applet_one.model_copy(deep=True)

        client.login(sam)
        subject_service = SubjectsService(session, sam.id)
        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        # create a relation between respondent and source
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=source_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() - datetime.timedelta(days=1)).isoformat(),
            },
        )
        # create a relation between respondent and target
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=target_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() - datetime.timedelta(days=1)).isoformat(),
            },
        )

        data.source_subject_id = source_subject.id
        data.target_subject_id = target_subject.id
        data.input_subject_id = applet_one_sam_subject.id

        # before posting the request, make sure that there are temporary relations
        assert await subject_service.get_relation(applet_one_sam_subject.id, source_subject.id)
        assert await subject_service.get_relation(applet_one_sam_subject.id, target_subject.id)

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.BAD_REQUEST, response.json()

    async def test_answer_activity_items_create_expired_temporary_relation_with_assignment_success(
        self,
        tom: User,
        answer_create_applet_one: AppletAnswerCreate,
        client: TestClient,
        session: AsyncSession,
        sam: User,
        applet_one: AppletFull,
        applet_one_sam_respondent,
        applet_one_sam_subject,
    ) -> None:
        client.login(tom)
        subject_service = SubjectsService(session, tom.id)

        data = answer_create_applet_one.model_copy(deep=True)

        client.login(sam)
        subject_service = SubjectsService(session, sam.id)
        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                email="source_subject@gettingcurious.com",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        # Create an assignment by source subject about target subject
        await ActivityAssignmentService(session).create_many(
            applet_id=applet_one.id,
            assignments_create=[
                ActivityAssignmentCreate(
                    activity_id=answer_create_applet_one.activity_id,
                    activity_flow_id=None,
                    respondent_subject_id=source_subject.id,
                    target_subject_id=target_subject.id,
                ),
            ],
        )

        # create a relation between respondent and source
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=source_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() - datetime.timedelta(days=1)).isoformat(),
            },
        )
        # create a relation between respondent and target
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=target_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() - datetime.timedelta(days=1)).isoformat(),
            },
        )

        data.source_subject_id = source_subject.id
        data.target_subject_id = target_subject.id
        data.input_subject_id = applet_one_sam_subject.id

        # before posting the request, make sure that there are temporary relations
        assert await subject_service.get_relation(applet_one_sam_subject.id, source_subject.id)
        assert await subject_service.get_relation(applet_one_sam_subject.id, target_subject.id)

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED, response.json()

    async def test_answer_get_export_data__answer_from_respondent(
        self,
        client: TestClient,
        tom: User,
        lucy: User,
        answer_create: AppletAnswerCreate,
        applet_one_lucy_respondent: AppletFull,
    ):
        client.login(lucy)
        data = answer_create.model_copy(deep=True)
        data.applet_id = applet_one_lucy_respondent.id
        data.version = applet_one_lucy_respondent.version
        data.activity_id = applet_one_lucy_respondent.activities[0].id
        data.flow_id = None
        data.answer.item_ids = [i.id for i in applet_one_lucy_respondent.activities[0].items]
        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        client.login(tom)
        response = await client.get(
            self.applet_answers_export_url.format(applet_id=str(applet_one_lucy_respondent.id)),
        )
        assert response.status_code == http.HTTPStatus.OK
        secret_user_id = response.json()["result"]["answers"][0]["respondentSecretId"]
        assert secret_user_id != f"[admin account] ({lucy.email_encrypted})"
        assert uuid.UUID(secret_user_id)

    async def test_answer_get_export_data__only_last_activity(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
        applet: AppletFull,
        applet_with_additional_item: AppletFull,  # next version of applet
    ):
        client.login(tom)
        response = await client.post(self.answer_url, data=answer_create)
        assert response.status_code == http.HTTPStatus.CREATED

        response = await client.get(
            self.applet_answers_export_url.format(applet_id=str(applet.id)), query={"activitiesLastVersion": True}
        )
        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"]["activities"][0]["id"] == str(applet_with_additional_item.activities[0].id)
        assert response.json()["result"]["activities"][0]["version"] == applet_with_additional_item.version
        assert (
            response.json()["result"]["activities"][0]["idVersion"]
            == f"{applet_with_additional_item.activities[0].id}_{applet_with_additional_item.version}"
        )

    async def test_answer_with_skipping_all(
        self,
        client: TestClient,
        tom: User,
        answer_create: AppletAnswerCreate,
    ):
        client.login(tom)
        response = await client.post(self.answer_url, data=answer_create)

        assert response.status_code == http.HTTPStatus.CREATED, response.json()

    async def test_answered_applet_activities_1(
        self,
        client: TestClient,
        tom: User,
        tom_answer: AnswerSchema,
        answer_create: AppletAnswerCreate,
        tom_applet_subject: Subject,
        session: AsyncSession,
    ):
        client.login(tom)
        response = await client.get(
            self.review_activities_url.format(applet_id=str(tom_answer.applet_id)),
            dict(
                targetSubjectId=tom_applet_subject.id,
                createdDate=datetime.datetime.now(datetime.UTC).date(),
            ),
        )

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 1
        assert len(response.json()["result"][0]["answerDates"]) == 1

        activity_id = tom_answer.activity_history_id.split("_")[0]
        answer_id = response.json()["result"][0]["answerDates"][0]["answerId"]
        response = await client.get(
            self.activity_answer_url.format(
                applet_id=str(tom_answer.applet_id),
                answer_id=answer_id,
                activity_id=activity_id,
            )
        )

        assert response.status_code == http.HTTPStatus.OK
        data = response.json()["result"]
        assert data["answer"]["events"] == answer_create.answer.events
        assert set(data["summary"]["identifier"]) == {"lastAnswerDate", "identifier", "userPublicKey"}
        assert data["summary"]["identifier"]["identifier"] == "encrypted_identifier"

    async def test_get_answer_activity(
        self, client: TestClient, tom: User, tom_applet_subject: SubjectSchema, applet: AppletFull, answer: AnswerSchema
    ):
        client.login(tom)
        response = await client.get(
            self.activity_answer_url.format(
                applet_id=str(applet.id),
                answer_id=answer.id,
                activity_id=applet.activities[0].id,
            )
        )
        assert response.status_code == http.HTTPStatus.OK
        response_json = response.json()

        result = response_json["result"]

        assert set(result.keys()) == {"activity", "answer", "summary"}

        result_answer = result["answer"]
        assert set(result_answer.keys()) == {
            "activityHistoryId",
            "activityId",
            "answer",
            "createdAt",
            "endDatetime",
            "events",
            "flowHistoryId",
            "id",
            "identifier",
            "itemIds",
            "migratedData",
            "submitId",
            "userPublicKey",
            "version",
            "sourceSubject",
        }
        assert result_answer["submitId"] == str(answer.submit_id)
        assert (
            result_answer["flowHistoryId"] == answer.flow_history_id
            if answer.flow_history_id
            else str(answer.flow_history_id)
        )

        assert set(result_answer.keys()) == {
            "activityHistoryId",
            "activityId",
            "answer",
            "createdAt",
            "endDatetime",
            "events",
            "flowHistoryId",
            "id",
            "identifier",
            "itemIds",
            "migratedData",
            "submitId",
            "userPublicKey",
            "version",
            "sourceSubject",
        }

        assert result_answer["id"] == str(answer.id)

        source_subject = result_answer["sourceSubject"]

        assert set(source_subject.keys()) == {
            "secretUserId",
            "nickname",
            "tag",
            "id",
            "lastSeen",
            "appletId",
            "userId",
            "firstName",
            "lastName",
        }
        assert source_subject["id"] == str(tom_applet_subject.id)
        assert source_subject["userId"] == str(tom.id)
        assert source_subject["secretUserId"] == tom_applet_subject.secret_user_id
        assert source_subject["nickname"] == tom_applet_subject.nickname
        assert source_subject["firstName"] == tom_applet_subject.first_name
        assert source_subject["lastName"] == tom_applet_subject.last_name
        assert source_subject["tag"] == tom_applet_subject.tag
        assert source_subject["lastSeen"] is None

    async def test_fail_answered_applet_not_existed_activities(
        self, client: TestClient, tom: User, applet: AppletFull, uuid_zero: uuid.UUID, answer: AnswerSchema
    ):
        client.login(tom)
        response = await client.get(
            self.activity_answer_url.format(
                applet_id=str(applet.id),
                answer_id=answer.id,
                activity_id=uuid_zero,
            )
        )
        assert response.status_code == http.HTTPStatus.NOT_FOUND

    async def test_applet_activity_answers(
        self, client: TestClient, tom: User, applet: AppletFull, answer: AnswerSchema
    ):
        client.login(tom)
        response = await client.get(
            self.activity_answers_url.format(
                applet_id=str(applet.id),
                activity_id=str(applet.activities[0].id),
            ),
        )

        assert response.status_code == http.HTTPStatus.OK, response.json()
        assert response.json()["count"] == 1

    async def test_applet_assessment_retrieve(
        self, client: TestClient, tom: User, answer_reviewable_activity: AnswerSchema
    ):
        client.login(tom)
        response = await client.get(
            self.assessment_answers_url.format(
                applet_id=str(answer_reviewable_activity.applet_id),
                answer_id=answer_reviewable_activity.id,
            )
        )

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"]

    async def test_applet_assessment_create(
        self,
        client: TestClient,
        tom: User,
        assessment_create: AssessmentAnswerCreate,
        answer_reviewable_activity: AnswerSchema,
        applet_with_reviewable_activity: AppletFull,
    ):
        client.login(tom)

        response = await client.post(
            self.assessment_answers_url.format(
                applet_id=str(answer_reviewable_activity.applet_id),
                answer_id=answer_reviewable_activity.id,
            ),
            data=assessment_create,
        )

        assert response.status_code == http.HTTPStatus.CREATED
        review_activity = next(i for i in applet_with_reviewable_activity.activities if i.is_reviewable)
        general_activity = next(i for i in applet_with_reviewable_activity.activities if not i.is_reviewable)

        response = await client.get(
            self.assessment_answers_url.format(
                applet_id=str(answer_reviewable_activity.applet_id),
                answer_id=answer_reviewable_activity.id,
            )
        )
        assert response.status_code == http.HTTPStatus.OK
        assessment: dict = response.json()["result"]
        assert assessment["answer"] == assessment_create.answer
        assert assessment["reviewerPublicKey"] == assessment_create.reviewer_public_key
        assert assessment["itemIds"] == [str(i) for i in assessment_create.item_ids]
        assert assessment["versions"] == [
            f"{general_activity.id}_{applet_with_reviewable_activity.version}",
            f"{review_activity.id}_{applet_with_reviewable_activity.version}",
        ]
        assert not assessment["itemsLast"] == general_activity.model_dump()["items"][0]
        assert not assessment["items"]

    @pytest.mark.usefixtures("assessment")
    async def test_get_review_assessment(
        self,
        client: TestClient,
        tom: User,
        answer_reviewable_activity: AnswerSchema,
        assessment_create: AssessmentAnswerCreate,
    ):
        client.login(tom)
        response = await client.get(
            self.answer_reviews_url.format(
                applet_id=str(answer_reviewable_activity.applet_id),
                answer_id=answer_reviewable_activity.id,
            )
        )
        assert response.status_code == http.HTTPStatus.OK
        assert set(response.json()["result"][0].keys()) == {
            "answer",
            "createdAt",
            "updatedAt",
            "id",
            "itemIds",
            "items",
            "reviewer",
            "reviewerPublicKey",
        }
        assert response.json()["count"] == 1
        review = response.json()["result"][0]
        assert review["answer"] == assessment_create.answer
        assert review["reviewerPublicKey"] == assessment_create.reviewer_public_key
        assert review["itemIds"] == [str(i) for i in assessment_create.item_ids]
        assert review["reviewer"]["firstName"] == tom.first_name
        assert review["reviewer"]["lastName"] == tom.last_name

    async def test_applet_activities(self, client: TestClient, tom: User, answer: AnswerSchema, tom_applet_subject):
        client.login(tom)

        response = await client.get(
            self.review_activities_url.format(applet_id=str(answer.applet_id)),
            dict(
                targetSubjectId=tom_applet_subject.id,
                createdDate=datetime.datetime.now(datetime.UTC).date(),
            ),
        )

        assert response.status_code == http.HTTPStatus.OK, response.json()
        assert response.json()["count"] == 1
        assert len(response.json()["result"][0]["answerDates"]) == 1

    async def test_add_note(self, client: TestClient, tom: User, answer: AnswerSchema, note_create_data: AnswerNote):
        client.login(tom)

        response = await client.post(self.answer_notes_url.format(**note_url_path_data(answer)), data=note_create_data)

        assert response.status_code == http.HTTPStatus.CREATED, response.json()

        response = await client.get(self.answer_notes_url.format(**note_url_path_data(answer)))

        assert response.status_code == http.HTTPStatus.OK, response.json()
        assert response.json()["count"] == 1
        note = response.json()["result"][0]
        assert note["note"] == note_create_data.note
        assert note["user"]["firstName"] == tom.first_name
        assert note["user"]["lastName"] == tom.last_name
        assert note["user"]["id"] == str(tom.id)
        # Just check that other columns in place
        assert note["id"]
        assert note["createdAt"]

    async def test_edit_note(self, client: TestClient, tom: User, answer: AnswerSchema, answer_note: AnswerNoteSchema):
        client.login(tom)

        note_new = answer_note.note + "new"

        response = await client.put(
            self.answer_note_detail_url.format(**note_url_path_data(answer), note_id=answer_note.id),
            dict(note=note_new),
        )
        assert response.status_code == http.HTTPStatus.OK

        response = await client.get(self.answer_notes_url.format(**note_url_path_data(answer)))

        assert response.status_code == http.HTTPStatus.OK, response.json()
        assert response.json()["count"] == 1
        assert response.json()["result"][0]["note"] == note_new

    async def test_delete_note(
        self, client: TestClient, tom: User, answer: AnswerSchema, answer_note: AnswerNoteSchema
    ):
        client.login(tom)
        note_id = answer_note.id

        response = await client.delete(
            self.answer_note_detail_url.format(**note_url_path_data(answer), note_id=note_id)
        )
        assert response.status_code == http.HTTPStatus.NO_CONTENT

        response = await client.get(self.answer_notes_url.format(**note_url_path_data(answer)))
        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 0

    async def test_answer_activity_items_create_for_not_respondent(
        self, client: TestClient, user: User, answer_create: AppletAnswerCreate
    ):
        client.login(user)
        response = await client.post(self.answer_url, data=answer_create)
        assert response.status_code == http.HTTPStatus.FORBIDDEN

    @pytest.mark.usefixtures("assessment")
    async def test_answers_export(
        self,
        client: TestClient,
        tom: User,
        answer_reviewable_activity_with_ts_offset: AnswerSchema,
        answer_reviewable_activity_with_tz_offset_create: AppletAnswerCreate,
    ):
        client.login(tom)
        response = await client.get(
            self.applet_answers_export_url.format(
                applet_id=str(answer_reviewable_activity_with_ts_offset.applet_id),
            )
        )

        assert response.status_code == http.HTTPStatus.OK
        resp_data = response.json()
        data = resp_data["result"]
        assert set(data.keys()) == {"answers", "activities"}
        # One answer, one answer with ts offset, one assessment
        assert len(data["answers"]) == 3
        assert resp_data["count"] == 3
        assessment = next(i for i in data["answers"] if i["reviewedAnswerId"] is not None)
        answer_with_tz = next(i for i in data["answers"] if i["tzOffset"] is not None)
        answer_for_review = next(i for i in data["answers"] if i["id"] == assessment["reviewedAnswerId"])
        # fmt: off
        expected_keys = {
            "activityHistoryId", "activityId", "answer", "appletHistoryId",
            "appletId", "createdAt", "events", "flowHistoryId", "flowId",
            "flowName", "id", "itemIds", "migratedData", "respondentId",
            "respondentSecretId", "reviewedAnswerId", "userPublicKey",
            "version", "submitId", "scheduledDatetime", "startDatetime",
            "endDatetime", "legacyProfileId", "migratedDate", "relation",
            "sourceSubjectId", "sourceSecretId", "sourceUserNickname", "sourceUserTag",
            "targetSubjectId", "targetSecretId", "targetUserNickname", "targetUserTag",
            "inputSubjectId", "inputSecretId", "inputUserNickname",
            "client", "tzOffset", "scheduledEventId", "scheduledEventHistoryId", "reviewedFlowSubmitId", "ehrDataFile"
        }
        # Comment for now, wtf is it
        # assert int(answer['startDatetime'] * 1000) == answer_item_create.start_time
        # fmt: on
        answer_reviewable_activity_with_tz_offset_create.answer.tz_offset = cast(
            int, answer_reviewable_activity_with_tz_offset_create.answer.tz_offset
        )
        assert answer_with_tz["tzOffset"] == answer_reviewable_activity_with_tz_offset_create.answer.tz_offset
        assert set(assessment.keys()) == expected_keys
        assert assessment["reviewedAnswerId"] == answer_for_review["id"]
        assert re.match(
            r"\[admin account\] \([0-9a-f]{8}\-[0-9a-f]{4}\-4[0-9a-f]{3}\-[89ab][0-9a-f]{3}\-[0-9a-f]{12}\)",
            answer_for_review["respondentSecretId"],
        )

    async def test_get_applet_answers_without_assessment(
        self, client: TestClient, tom: User, applet: AppletFull, answer_shell_account_target
    ):
        client.login(tom)
        response = await client.get(
            self.applet_answers_export_url.format(
                applet_id=str(applet.id),
            )
        )

        assert response.status_code == http.HTTPStatus.OK
        resp_data = response.json()
        data = resp_data["result"]
        assert len(data["answers"]) == 1
        assert resp_data["count"] == 1
        assert data["answers"][0]["respondentId"] == str(tom.id)
        respondent_secret_id = data["answers"][0]["respondentSecretId"].split(" ")[-1].strip("()")
        assert respondent_secret_id == answer_shell_account_target["respondent_secret_user_id"]

    @pytest.mark.parametrize(
        "user_fixture, exp_cnt",
        (
            ("lucy", 0),
            ("tom", 1),  # Tom is respondent for the 'answer' fixture
        ),
    )
    async def test_get_applet_answers_export_filter_by_respondent_id(
        self,
        client: TestClient,
        tom: User,
        answer: AnswerSchema,
        request: FixtureRequest,
        user_fixture: str,
        exp_cnt: int,
    ):
        client.login(tom)
        respondent: User = request.getfixturevalue(user_fixture)
        response = await client.get(
            self.applet_answers_export_url.format(
                applet_id=str(answer.applet_id),
            ),
            dict(respondentIds=str(respondent.id)),
        )

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == exp_cnt
        assert len(response.json()["result"]["answers"]) == exp_cnt

    async def test_get_activity_identifiers(
        self, client: TestClient, tom: User, answer_create: AppletAnswerCreate, applet: AppletFull
    ):
        client.login(tom)
        identifier_url = self.activity_identifiers_url.format(
            applet_id=str(applet.id), activity_id=str(applet.activities[0].id)
        )
        identifier_url = f"{identifier_url}?respondentId={tom.id}"
        response = await client.get(identifier_url)
        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 0

        created_at = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        data = answer_create.model_copy(deep=True)
        data.created_at = created_at

        response = await client.post(self.answer_url, data=data)
        assert response.status_code == http.HTTPStatus.CREATED

        response = await client.get(identifier_url)
        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 1
        assert response.json()["result"][0]["identifier"] == answer_create.answer.identifier
        assert response.json()["result"][0]["userPublicKey"] == answer_create.answer.user_public_key
        assert datetime.datetime.fromisoformat(response.json()["result"][0]["lastAnswerDate"]) == created_at

    async def test_get_flow_identifiers(
        self,
        mock_kiq_report,
        client,
        tom: User,
        applet_with_flow: AppletFull,
        applet_with_flow_answer_create: list[AppletAnswerCreate],
        tom_answer_activity_flow_multiple,
        session,
    ):
        applet = applet_with_flow
        answers = applet_with_flow_answer_create
        client.login(tom)

        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet.id)
        assert tom_subject
        for flow in applet.activity_flows:
            flow_answers = [
                answer for answer in answers if answer.flow_id == flow.id and answer.answer.identifier is not None
            ]

            identifier_url = self.flow_identifiers_url.format(applet_id=applet.id, flow_id=flow.id)
            response = await client.get(identifier_url, dict(targetSubjectId=tom_subject.id))

            assert response.status_code == 200
            data = response.json()
            assert data["count"] == len(flow_answers)
            data = data["result"]
            for i, _answer in enumerate(flow_answers):
                assert set(data[i].keys()) == {"identifier", "userPublicKey", "lastAnswerDate"}
                assert data[i]["identifier"] == _answer.answer.identifier
                assert data[i]["userPublicKey"] == _answer.answer.user_public_key

    async def test_get_flow_identifiers_incomplete_submission(
        self,
        mock_kiq_report,
        client,
        tom: User,
        applet_with_flow: AppletFull,
        applet_with_flow_answer_create: list[AppletAnswerCreate],
        tom_answer_activity_flow_incomplete,
        session,
    ):
        applet = applet_with_flow
        client.login(tom)

        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet.id)
        assert tom_subject

        # Use flow[1] which is the incomplete flow from the fixture
        identifier_url = self.flow_identifiers_url.format(
            applet_id=applet.id, flow_id=applet_with_flow.activity_flows[1].id
        )
        response = await client.get(identifier_url, dict(targetSubjectId=tom_subject.id))

        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 0
        assert data["result"] == []

    # TODO: Move to another place, not needed any answer for test
    async def test_get_all_activity_versions_for_applet(self, client: TestClient, tom: User, applet: AppletFull):
        client.login(tom)

        response = await client.get(
            self.activity_versions_url.format(
                applet_id=str(applet.id),
                activity_id=str(applet.activities[0].id),
            )
        )

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 1
        assert response.json()["result"][0]["version"] == applet.version
        assert response.json()["result"][0]["createdAt"]

    async def test_get_summary_activities_no_answer_no_performance_task(
        self, client: TestClient, tom: User, applet: AppletFull
    ):
        client.login(tom)

        response = await client.get(
            self.summary_activities_url.format(
                applet_id=str(applet.id),
            )
        )

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 1
        assert response.json()["result"][0]["name"] == applet.activities[0].name
        assert response.json()["result"][0]["id"] == str(applet.activities[0].id)
        assert not response.json()["result"][0]["isPerformanceTask"]
        assert not response.json()["result"][0]["hasAnswer"]

    async def test_get_flow_versions(self, client, tom, applet_with_flow: AppletFull):
        client.login(tom)

        response = await client.get(
            self.flow_versions_url.format(
                applet_id=applet_with_flow.id,
                flow_id=applet_with_flow.activity_flows[0].id,
            )
        )

        assert response.status_code == 200
        assert response.json()["count"] == 1
        data = response.json()["result"]
        assert set(data[0].keys()) == {"version", "createdAt"}
        assert response.json()["result"][0]["version"] == applet_with_flow.version

    @pytest.mark.usefixtures("answer")
    async def test_get_summary_activities_has_answer_no_performance_task(
        self, client: TestClient, tom: User, applet: AppletFull, tom_applet_subject
    ):
        client.login(tom)

        response = await client.get(
            self.summary_activities_url.format(
                applet_id=str(applet.id),
            ),
            query={"targetSubjectId": tom_applet_subject.id},
        )

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 1
        activity = response.json()["result"][0]
        assert activity["name"] == applet.activities[0].name
        assert activity["id"] == str(applet.activities[0].id)
        assert not activity["isPerformanceTask"]
        assert activity["hasAnswer"]

    async def test_get_summary_activities_performance_tasks_no_answers(
        self, client: TestClient, tom: User, applet_with_all_performance_tasks: AppletFull
    ):
        client.login(tom)

        response = await client.get(
            self.summary_activities_url.format(
                applet_id=str(applet_with_all_performance_tasks.id),
            )
        )

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == len(applet_with_all_performance_tasks.activities)
        applet_with_all_performance_tasks.activities.sort(key=lambda x: x.id)
        sorted_result = sorted(response.json()["result"], key=lambda x: x["id"])
        for exp, act in zip(applet_with_all_performance_tasks.activities, sorted_result):
            assert act["id"] == str(exp.id)
            assert act["name"] == exp.name
            assert act["isPerformanceTask"]
            assert not act["hasAnswer"]

    async def test_store_client_meta(
        self, client: TestClient, session: AsyncSession, tom: User, answer_create: AppletAnswerCreate
    ):
        client.login(tom)
        response = await client.post(self.answer_url, data=answer_create)
        assert response.status_code == http.HTTPStatus.CREATED

        db_result = await session.execute(select(AnswerSchema))
        res: AnswerSchema = db_result.scalars().first()
        assert res.client["app_id"] == answer_create.client.app_id
        assert res.client["app_version"] == answer_create.client.app_version
        assert res.client["width"] == answer_create.client.width
        assert res.client["height"] == answer_create.client.height

    async def test_activity_answers_by_identifier(
        self, client: TestClient, tom: User, answer: AnswerSchema, answer_create: AppletAnswerCreate
    ):
        client.login(tom)

        response = await client.get(
            self.activity_answers_url.format(
                applet_id=str(answer_create.applet_id),
                activity_id=str(answer_create.activity_id),
            ),
            query={"emptyIdentifiers": False, "identifiers": answer_create.answer.identifier},
        )

        assert response.status_code == http.HTTPStatus.OK
        result = response.json()
        assert result["count"] == 1
        assert result["result"][0]["answerId"] == str(answer.id)

    async def test_summary_restricted_for_reviewer_if_external_respondent(
        self, client: TestClient, user: User, user_reviewer_applet_one: AppletFull
    ):
        client.login(user)

        response = await client.get(self.summary_activities_url.format(applet_id=str(user_reviewer_applet_one.id)))

        assert response.status_code == http.HTTPStatus.FORBIDDEN

    async def test_public_answer_with_zero_start_time_end_time_timestamps(
        self, client: TestClient, answer_create_public_applet: AppletAnswerCreate
    ):
        create_data = answer_create_public_applet.model_dump()
        create_data["answer"]["start_time"] = 0
        create_data["answer"]["end_time"] = 0

        response = await client.post(self.public_answer_url, data=create_data)

        assert response.status_code == http.HTTPStatus.CREATED

    async def test_check_existence_answer_exists(self, client: TestClient, tom: User, answer: AnswerSchema):
        client.login(tom)
        data = {
            "applet_id": str(answer.applet_id),
            "activity_id": answer.activity_history_id.split("_")[0],
        }
        resp = await client.post(self.check_existence_url, data=data)
        assert resp.status_code == http.HTTPStatus.OK
        assert resp.json()["result"]["exists"]

    @pytest.mark.parametrize(
        "column,value",
        (("activity_id", "00000000-0000-0000-0000-000000000000_99"),),
    )
    async def test_check_existence_answer_does_not_exist(
        self, client: TestClient, tom: User, answer: AnswerSchema, column: str, value: str
    ):
        client.login(tom)
        data = {
            "applet_id": str(answer.applet_id),
            "activity_id": answer.activity_history_id.split("_")[0],
        }
        data[column] = value
        resp = await client.post(self.check_existence_url, data=data)
        assert resp.status_code == http.HTTPStatus.OK
        assert not resp.json()["result"]["exists"]

    async def test_check_existence_answer_does_not_exist__not_answer_applet(
        self, client: TestClient, tom: User, answer: AnswerSchema, applet_one: AppletFull
    ):
        client.login(tom)
        data = {
            "applet_id": str(applet_one.id),
            "activity_id": answer.activity_history_id.split("_")[0],
        }
        resp = await client.post(self.check_existence_url, data=data)
        assert resp.status_code == http.HTTPStatus.OK
        assert not resp.json()["result"]["exists"]

    @pytest.mark.usefixtures("applet_lucy_respondent")
    async def test_check_existence_answer_submit_same_time(
        self, client: TestClient, tom: User, answer: AnswerSchema, lucy: User
    ):
        client.login(tom)
        data = {
            "appletId": str(answer.applet_id),
            "activityId": answer.activity_history_id.split("_")[0],
            "submitId": str(answer.submit_id),
        }
        resp = await client.post(self.check_existence_url, data=data)
        assert resp.status_code == http.HTTPStatus.OK
        assert resp.json()["result"]["exists"]

        data["submitId"] = str(uuid.uuid4())
        resp = await client.post(self.check_existence_url, data=data)
        assert resp.status_code == http.HTTPStatus.OK
        assert not resp.json()["result"]["exists"]

        del data["submitId"]
        client.login(lucy)
        resp = await client.post(self.check_existence_url, data=data)
        assert resp.status_code == http.HTTPStatus.OK
        assert not resp.json()["result"]["exists"]

    @pytest.mark.parametrize(
        "user_fixture_name,expected_code",
        (
            ("tom", http.HTTPStatus.NO_CONTENT),  # owner
            ("lucy", http.HTTPStatus.FORBIDDEN),  # not in applet
            ("bob", http.HTTPStatus.FORBIDDEN),  # reviewer
        ),
    )
    async def test_review_delete(
        self,
        tom_answer_create_data,
        tom_answer_assessment_create_data,
        client,
        tom,
        applet_with_reviewable_activity,
        session,
        bob_reviewer_in_applet_with_reviewable_activity,
        user_fixture_name,
        expected_code,
        request,
        tom_answer_on_reviewable_applet,
        tom_review_answer,
    ):
        login_user = request.getfixturevalue(user_fixture_name)
        client.login(login_user)
        assessment = await AnswerItemsCRUD(session).get_assessment(tom_answer_on_reviewable_applet.id, tom.id)
        assert assessment
        response = await client.delete(
            self.assessment_delete_url.format(
                applet_id=str(applet_with_reviewable_activity.id),
                answer_id=tom_answer_on_reviewable_applet.id,
                assessment_id=assessment.id,
            )
        )
        assert response.status_code == expected_code
        assessment = await AnswerItemsCRUD(session).get_assessment(tom_answer_on_reviewable_applet.id, tom.id)
        if expected_code == 204:
            assert not assessment
        else:
            assert assessment

    async def test_summary_activities_submitted_without_answers(
        self,
        client,
        tom,
        applet_with_reviewable_activity,
    ):
        client.login(tom)
        applet_id = applet_with_reviewable_activity.id
        response = await client.get(
            self.summary_activities_url.format(
                applet_id=str(applet_id),
            )
        )
        assert response.status_code == http.HTTPStatus.OK
        payload = response.json()
        actual_last_date = payload["result"][0]["lastAnswerDate"]
        assert actual_last_date is None

    async def test_get_all_types_of_activity_identifiers(
        self, client, tom: User, applet: AppletFull, session, tom_answer_item_for_applet, tom_applet_subject
    ):
        client.login(tom)
        identifier_url = self.activity_identifiers_url.format(
            applet_id=str(applet.id), activity_id=str(applet.activities[0].id)
        )
        identifier_url = f"{identifier_url}?targetSubjectId={tom_applet_subject.id}"

        answer_items = [
            # Migrated not encrypted
            AnswerItemSchema(
                **tom_answer_item_for_applet,
                identifier="unencrypted identifier",
                migrated_data=dict(is_identifier_encrypted=False),
            ),
            # Migrated encrypted
            AnswerItemSchema(
                **tom_answer_item_for_applet,
                identifier="encrypted identifier",
                user_public_key="user_public_key",
                migrated_data=dict(is_identifier_encrypted=True),
            ),
            # Not migrated
            AnswerItemSchema(
                **tom_answer_item_for_applet,
                identifier="identifier",
                user_public_key="user_public_key",
                migrated_data=None,
            ),
        ]
        for answer_item in answer_items:
            await AnswerItemsCRUD(session).create(answer_item)

        res = await client.get(identifier_url)
        assert res.status_code == http.HTTPStatus.OK
        payload = res.json()
        assert payload["count"] == len(answer_items)
        for identifier in payload["result"]:
            assert "lastAnswerDate" in identifier
            if identifier["identifier"] in ["encrypted identifier", "identifier"]:
                assert "userPublicKey" in identifier

    async def test_summary_activities_submitted_date_with_answers(
        self,
        client,
        tom,
        applet_with_reviewable_activity,
        session,
    ):
        client.login(tom)
        applet_id = applet_with_reviewable_activity.id
        answer_service = AnswerService(session, tom.id)
        submit_dates = []
        for i in range(2):
            answer = await answer_service.create_answer(
                AppletAnswerCreate(
                    applet_id=applet_with_reviewable_activity.id,
                    version=applet_with_reviewable_activity.version,
                    submit_id=uuid.uuid4(),
                    activity_id=applet_with_reviewable_activity.activities[0].id,
                    answer=ItemAnswerCreate(
                        item_ids=[applet_with_reviewable_activity.activities[0].items[0].id],
                        start_time=datetime.datetime.now(datetime.UTC),
                        end_time=datetime.datetime.now(datetime.UTC),
                        user_public_key=str(tom.id),
                    ),
                    client=ClientMeta(app_id=f"{uuid.uuid4()}", app_version="1.1", width=984, height=623),
                    consent_to_share=False,
                )
            )
            submit_dates.append(answer.created_at)

        response = await client.get(
            self.summary_activities_url.format(
                applet_id=str(applet_id),
            )
        )
        assert response.status_code == 200
        payload = response.json()
        expected_last_date = str(max(submit_dates))
        actual_last_date = payload["result"][0]["lastAnswerDate"].replace("T", " ")
        assert actual_last_date == expected_last_date

    async def test_answer_reviewer_count_for_multiple_reviews(
        self,
        client,
        tom,
        applet_with_reviewable_activity,
        tom_answer_on_reviewable_applet,
        tom_review_answer,
        bob_review_answer,
        lucy_review_answer,
    ):
        client.login(tom)
        applet_id = applet_with_reviewable_activity.id
        activity_id = applet_with_reviewable_activity.activities[0].id
        url = self.activity_answers_url.format(applet_id=str(applet_id), activity_id=str(activity_id))
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert payload["result"][0]["reviewCount"]["mine"] == 1
        assert payload["result"][0]["reviewCount"]["other"] == 2

    async def test_answer_reviewer_count_for_one_own_review(
        self,
        client,
        tom,
        applet_with_reviewable_activity: AppletFull,
        tom_answer_on_reviewable_applet,
        tom_review_answer,
    ):
        client.login(tom)
        applet_id = applet_with_reviewable_activity.id
        activity_id = applet_with_reviewable_activity.activities[0].id
        url = self.activity_answers_url.format(applet_id=str(applet_id), activity_id=str(activity_id))
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert payload["result"][0]["reviewCount"]["mine"] == 1
        assert payload["result"][0]["reviewCount"]["other"] == 0

    async def test_answer_reviewer_count_for_one_other_review(
        self,
        client,
        tom,
        applet_with_reviewable_activity: AppletFull,
        tom_answer_on_reviewable_applet,
        bob_review_answer,
    ):
        client.login(tom)
        applet_id = applet_with_reviewable_activity.id
        activity_id = applet_with_reviewable_activity.activities[0].id
        url = self.activity_answers_url.format(applet_id=str(applet_id), activity_id=str(activity_id))
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert payload["result"][0]["reviewCount"]["mine"] == 0
        assert payload["result"][0]["reviewCount"]["other"] == 1

    @pytest.mark.parametrize(
        "user_fixture,role",
        (
            ("tom", Role.OWNER),
            ("lucy", Role.MANAGER),
            ("bob", Role.REVIEWER),
        ),
    )
    async def test_owner_can_view_all_reviews_other_can_see_empty_encrypted_data(
        self,
        bob_reviewer_in_applet_with_reviewable_activity,
        lucy_manager_in_applet_with_reviewable_activity,
        tom_answer_on_reviewable_applet,
        tom_review_answer,
        bob_review_answer,
        client,
        tom,
        applet_with_reviewable_activity,
        session,
        request,
        user_fixture,
        role,
    ):
        login_user = request.getfixturevalue(user_fixture)
        client.login(login_user)
        result = await client.get(
            self.answer_reviews_url.format(
                applet_id=applet_with_reviewable_activity.id, answer_id=tom_answer_on_reviewable_applet.id
            )
        )
        assert result.status_code == 200
        payload = result.json()
        assert payload
        assert payload["count"] == 2

        results = payload["result"]
        for review in results:
            reviewer_id = uuid.UUID(review["reviewer"]["id"])
            if role == Role.REVIEWER and login_user.id != reviewer_id:
                assert review["answer"] is None
                assert review["reviewerPublicKey"] is None
            else:
                assert review["answer"] is not None
                assert review["reviewerPublicKey"] is not None

    async def test_get_summary_activities_after_upgrading_version(
        self,
        client,
        tom,
        applet_with_reviewable_activity,
        tom_answer_on_reviewable_applet,
        session,
    ):
        client.login(tom)
        answer_crud = AnswersCRUD(session)
        answer = await answer_crud.get_by_id(tom_answer_on_reviewable_applet.id)

        # Downgrade version on answer
        activity_id = answer.activity_history_id.split("_")[0]
        answer.activity_history_id = f"{activity_id}_1.0.0"
        answer.version = "1.0.0"
        await answer_crud._update_one("id", answer.id, answer)

        response = await client.get(
            self.summary_activities_url.format(
                applet_id=str(applet_with_reviewable_activity.id),
            )
        )
        assert response.status_code == 200
        assert response.json()["count"] == 1
        assert response.json()["result"][0]["hasAnswer"] is True

    async def test_review_flows_one_answer(
        self, mock_kiq_report, client, tom: User, applet_with_flow: AppletFull, tom_answer_activity_flow, session
    ):
        client.login(tom)
        url = self.review_flows_url.format(applet_id=applet_with_flow.id)

        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_with_flow.id)
        assert tom_subject

        response = await client.get(
            url,
            dict(
                targetSubjectId=tom_subject.id,
                createdDate=datetime.datetime.now(datetime.UTC).date(),
            ),
        )
        assert response.status_code == 200
        data = response.json()
        assert "result" in data
        data = data["result"]
        assert len(data) == len(applet_with_flow.activity_flows)
        assert set(data[0].keys()) == {"id", "name", "answerDates", "lastAnswerDate"}
        for i, row in enumerate(data):
            assert row["id"] == str(applet_with_flow.activity_flows[i].id)
            assert row["name"] == applet_with_flow.activity_flows[i].name
        assert len(data[0]["answerDates"]) == 1
        assert set(data[0]["answerDates"][0].keys()) == {"submitId", "createdAt", "endDatetime"}
        assert len(data[1]["answerDates"]) == 0

    async def test_review_flows_one_answer_incomplete_submission(
        self,
        mock_kiq_report,
        client,
        tom: User,
        applet_with_flow: AppletFull,
        tom_answer_activity_flow_incomplete,
        session,
    ):
        client.login(tom)
        url = self.review_flows_url.format(applet_id=applet_with_flow.id)

        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_with_flow.id)
        assert tom_subject

        response = await client.get(
            url,
            dict(
                targetSubjectId=tom_subject.id,
                createdDate=datetime.datetime.now(datetime.UTC).date(),
            ),
        )
        assert response.status_code == 200
        data = response.json()
        assert "result" in data
        data = data["result"]
        assert len(data) == len(applet_with_flow.activity_flows)
        assert set(data[0].keys()) == {"id", "name", "answerDates", "lastAnswerDate"}
        for i, row in enumerate(data):
            assert row["id"] == str(applet_with_flow.activity_flows[i].id)
            assert row["name"] == applet_with_flow.activity_flows[i].name
        assert len(data[0]["answerDates"]) == 0
        assert len(data[1]["answerDates"]) == 0

    async def test_review_flows_multiple_answers(
        self,
        mock_kiq_report,
        client,
        tom: User,
        applet_with_flow: AppletFull,
        tom_answer_activity_flow_multiple,
        session,
    ):
        client.login(tom)
        url = self.review_flows_url.format(applet_id=applet_with_flow.id)
        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_with_flow.id)
        assert tom_subject
        response = await client.get(
            url,
            dict(
                targetSubjectId=tom_subject.id,
                createdDate=datetime.datetime.now(datetime.UTC).date(),
            ),
        )
        assert response.status_code == 200
        data = response.json()
        assert "result" in data
        data = data["result"]
        assert len(data) == len(applet_with_flow.activity_flows)
        assert len(data[0]["answerDates"]) == 2
        assert len(data[1]["answerDates"]) == 1

    async def test_flow_submission(
        self,
        client: TestClient,
        tom: User,
        applet_with_flow: AppletFull,
        tom_answer_activity_flow: AnswerSchema,
        tom_applet_with_flow_subject: Subject,
    ):
        client.login(tom)
        url = self.flow_submission_url.format(
            applet_id=applet_with_flow.id,
            flow_id=applet_with_flow.activity_flows[0].id,
            submit_id=tom_answer_activity_flow.submit_id,
        )
        response = await client.get(url)
        assert response.status_code == 200
        data = response.json()
        assert "result" in data
        data = data["result"]
        assert set(data.keys()) == {"flow", "submission", "summary"}
        assert data["submission"]["isCompleted"] is True
        assert len(data["submission"]["answers"]) == len(applet_with_flow.activity_flows[0].items)
        answer_data = data["submission"]["answers"][0]
        # fmt: off
        assert set(answer_data.keys()) == {
            "activityHistoryId", "activityId", "answer", "createdAt", "endDatetime", "events", "flowHistoryId", "id",
            "identifier", "itemIds", "migratedData", "submitId", "userPublicKey", "version", "sourceSubject"
        }
        assert answer_data["submitId"] == str(tom_answer_activity_flow.submit_id)
        assert answer_data["flowHistoryId"] == str(tom_answer_activity_flow.flow_history_id)

        source_subject = answer_data["sourceSubject"]

        assert set(source_subject.keys()) == {"secretUserId", "nickname", "tag", "id", "lastSeen", "appletId", "userId",
                                              "firstName", "lastName"}
        assert source_subject["id"] == str(tom_applet_with_flow_subject.id)
        assert source_subject["userId"] == str(tom.id)
        assert source_subject["secretUserId"] == tom_applet_with_flow_subject.secret_user_id
        assert source_subject["nickname"] == tom_applet_with_flow_subject.nickname
        assert source_subject["firstName"] == tom_applet_with_flow_subject.first_name
        assert source_subject["lastName"] == tom_applet_with_flow_subject.last_name
        assert source_subject["tag"] == tom_applet_with_flow_subject.tag
        assert source_subject["lastSeen"] is None

        assert set(data["flow"].keys()) == {
            "id", "activities", "autoAssign", "createdAt", "description", "hideBadge", "idVersion", "isHidden",
            "isSingleReport",
            "name", "order", "reportIncludedActivityName", "reportIncludedItemName"
        }
        assert len(data["flow"]["activities"]) == len(applet_with_flow.activity_flows[0].items)
        assert set(data["flow"]["activities"][0].keys()) == {
            "createdAt", "isSkippable", "showAllAtOnce", "subscaleSetting", "order", "name", "isHidden",
            "scoresAndReports", "isReviewable", "idVersion", "items", "performanceTaskType", "responseIsEditable",
            "appletId", "reportIncludedItemName", "description", "id", "splashScreen", "image"
        }
        assert len(data["flow"]["activities"][0]["items"]) == len(applet_with_flow.activities[0].items)
        assert set(data["flow"]["activities"][0]["items"][0].keys()) == {
            "activityId", "allowEdit", "conditionalLogic", "config", "id", "idVersion", "isHidden", "name", "order",
            "question", "responseType", "responseValues"
        }
        assert data["flow"]["idVersion"] == tom_answer_activity_flow.flow_history_id

        assert set(data["summary"].keys()) == {"identifier", "endDatetime", "version", "createdAt"}
        assert data["summary"]["createdAt"] == tom_answer_activity_flow.created_at.strftime("%Y-%m-%dT%H:%M:%S.%f")
        assert data["summary"]["version"] == tom_answer_activity_flow.version

        assert set(data["summary"]["identifier"]) == {"lastAnswerDate", "identifier", "userPublicKey"}
        assert data["summary"]["identifier"]["identifier"] == "encrypted_identifier"
        # fmt: on

    async def test_flow_submission_incomplete(
        self, client, tom: User, applet_with_flow: AppletFull, tom_answer_activity_flow_incomplete
    ):
        client.login(tom)
        url = self.flow_submission_url.format(
            applet_id=applet_with_flow.id,
            flow_id=applet_with_flow.activity_flows[1].id,  # Use flow[1] which matches the fixture
            submit_id=tom_answer_activity_flow_incomplete.submit_id,
        )
        response = await client.get(url)
        assert response.status_code == 200
        data = response.json()
        assert "result" in data
        data = data["result"]
        assert set(data.keys()) == {"flow", "submission", "summary"}
        assert data["submission"]["isCompleted"] is False
        # Only 1 answer submitted out of 3 activities in flow[1]
        assert len(data["submission"]["answers"]) == 1

    async def test_flow_submission_no_flow(
        self, client, tom: User, applet_with_flow: AppletFull, tom_answer_activity_no_flow
    ):
        client.login(tom)
        url = self.flow_submission_url.format(
            applet_id=applet_with_flow.id,
            flow_id=applet_with_flow.activity_flows[0].id,
            submit_id=tom_answer_activity_no_flow.submit_id,
        )
        response = await client.get(url)
        assert response.status_code == 404

    async def test_summary_for_activity_flow_with_answer(
        self, client, tom: User, applet_with_flow: AppletFull, tom_answer_on_reviewable_applet, tom_answer_activity_flow
    ):
        client.login(tom)
        url = self.summary_activity_flows_url.format(applet_id=applet_with_flow.id)
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert payload

        # TODO need proper ordering
        flow_id = str(applet_with_flow.activity_flows[0].id)
        flow_data = None
        for row in payload["result"]:
            if row["id"] == flow_id:
                flow_data = row
                break
        assert flow_data
        assert flow_data["name"] == applet_with_flow.activity_flows[0].name
        assert flow_data["hasAnswer"] is True

    async def test_summary_for_activity_flow_without_answer(
        self, client, tom: User, applet_with_flow: AppletFull, tom_answer_on_reviewable_applet
    ):
        client.login(tom)
        url = self.summary_activity_flows_url.format(applet_id=applet_with_flow.id)
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert payload
        assert payload["count"] == len(applet_with_flow.activity_flows)

        # TODO need proper ordering
        flow_id = str(applet_with_flow.activity_flows[0].id)
        flow_data = None
        for row in payload["result"]:
            if row["id"] == flow_id:
                flow_data = row
                break
        assert flow_data
        assert flow_data["name"] == applet_with_flow.activity_flows[0].name
        assert flow_data["hasAnswer"] is False

    async def test_get_flow_submissions(
        self, mock_kiq_report, client, tom: User, applet_with_flow: AppletFull, tom_answer_activity_flow, session
    ):
        client.login(tom)
        url = self.flow_submissions_url.format(
            applet_id=applet_with_flow.id,
            flow_id=applet_with_flow.activity_flows[0].id,
        )

        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_with_flow.id)
        assert tom_subject
        response = await client.get(url, dict(targetSubjectId=tom_subject.id))
        assert response.status_code == 200
        data = response.json()
        assert set(data.keys()) == {"result", "count"}
        assert data["count"] == 1
        data = data["result"]
        assert set(data.keys()) == {"flows", "submissions"}

        assert len(data["submissions"]) == 1
        submission_data = data["submissions"][0]
        assert set(submission_data.keys()) == {
            "answers",
            "appletId",
            "createdAt",
            "endDatetime",
            "flowHistoryId",
            "isCompleted",
            "reviewCount",
            "submitId",
            "version",
        }
        assert submission_data["submitId"] == str(tom_answer_activity_flow.submit_id)
        answer_data = submission_data["answers"][0]
        assert answer_data["flowHistoryId"] == str(tom_answer_activity_flow.flow_history_id)

        assert len(data["flows"]) == 1
        flow_data = data["flows"][0]
        # fmt: off
        assert set(flow_data.keys()) == {
            "id", "activities", "autoAssign", "createdAt", "description", "hideBadge", "idVersion", "isHidden",
            "isSingleReport", "name", "order", "reportIncludedActivityName", "reportIncludedItemName"
        }
        assert len(flow_data["activities"]) == len(applet_with_flow.activity_flows[0].items)
        assert set(flow_data["activities"][0].keys()) == {
            "createdAt", "isSkippable", "showAllAtOnce", "subscaleSetting", "order", "name", "isHidden",
            "scoresAndReports", "isReviewable", "idVersion", "items", "performanceTaskType", "responseIsEditable",
            "appletId", "reportIncludedItemName", "description", "id", "splashScreen", "image"
        }
        assert len(flow_data["activities"][0]["items"]) == len(applet_with_flow.activities[0].items)
        assert set(flow_data["activities"][0]["items"][0].keys()) == {
            "activityId", "allowEdit", "conditionalLogic", "config", "id", "idVersion", "isHidden", "name", "order",
            "question", "responseType", "responseValues"
        }
        # fmt: on
        assert flow_data["idVersion"] == tom_answer_activity_flow.flow_history_id

    async def test_get_flow_submissions_incomplete(
        self,
        mock_kiq_report,
        client,
        tom: User,
        applet_with_flow: AppletFull,
        tom_answer_activity_flow_incomplete,
        session,
    ):
        client.login(tom)
        url = self.flow_submissions_url.format(
            applet_id=applet_with_flow.id,
            flow_id=applet_with_flow.activity_flows[1].id,  # Use flow[1] which matches the fixture
        )

        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_with_flow.id)
        assert tom_subject
        response = await client.get(url, dict(targetSubjectId=tom_subject.id))
        assert response.status_code == 200
        data = response.json()
        assert set(data.keys()) == {"result", "count"}
        assert data["count"] == 0
        data = data["result"]
        assert set(data.keys()) == {"flows", "submissions"}

        assert len(data["submissions"]) == 0

    @pytest.mark.parametrize(
        "query_params",
        (
            dict(identifiers="nothing"),
            dict(versions="0.0.0"),
            dict(targetSubjectId=str(uuid.uuid4())),
        ),
    )
    async def test_get_flow_submissions_filters_no_data(
        self,
        mock_kiq_report,
        client,
        tom: User,
        applet_with_flow: AppletFull,
        tom_answer_activity_flow,
        session,
        query_params,
    ):
        client.login(tom)
        url = self.flow_submissions_url.format(
            applet_id=applet_with_flow.id,
            flow_id=applet_with_flow.activity_flows[0].id,
        )
        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_with_flow.id)
        assert tom_subject
        query_params.setdefault("targetSubjectId", tom_subject.id)
        response = await client.get(url, query_params)
        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 0
        assert not data["result"]["submissions"]
        assert not data["result"]["flows"]

    @pytest.mark.parametrize(
        "flow_index,query_params,total",
        (
            (0, dict(identifiers="encrypted_identifier"), 1),
            (0, dict(identifiers="encrypted_identifierf1a2"), 1),
            (0, dict(identifiers="encrypted_identifier,encrypted_identifierf1a2"), 2),
            (0, dict(versions="1.1.0"), 2),
            (1, dict(versions="1.1.0"), 1),
            (1, dict(identifiers="encrypted_identifierf2a1"), 1),
        ),
    )
    async def test_get_flow_submissions_filters(
        self,
        mock_kiq_report,
        client,
        tom: User,
        applet_with_flow: AppletFull,
        applet_with_flow_answer_create: list[AppletAnswerCreate],
        tom_answer_activity_flow_multiple,
        session,
        flow_index,
        query_params,
        total,
    ):
        client.login(tom)
        flow_id = applet_with_flow.activity_flows[flow_index].id
        url = self.flow_submissions_url.format(
            applet_id=applet_with_flow.id,
            flow_id=flow_id,
        )
        submissions = defaultdict(list)
        for answer in applet_with_flow_answer_create:
            if answer.flow_id != flow_id:
                continue
            if versions := query_params.get("versions"):
                if answer.version not in versions.split(","):
                    continue
            submissions[answer.submit_id].append(answer)
        # apply filters
        filtered_submissions = {}
        for submit_id, _answers in submissions.items():
            if identifiers := query_params.get("identifiers"):
                if not any(a.answer.identifier in identifiers.split(",") for a in _answers):
                    continue
            filtered_submissions[submit_id] = _answers

        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_with_flow.id)
        assert tom_subject
        query_params.setdefault("targetSubjectId", tom_subject.id)
        response = await client.get(url, query_params)
        assert response.status_code == 200
        data = response.json()
        assert data["count"] == total
        assert data["count"] == len(filtered_submissions)
        assert len(data["result"]["submissions"]) == data["count"]
        for s in data["result"]["submissions"]:
            submit_id = uuid.UUID(s["submitId"])
            assert submit_id in filtered_submissions
            assert len(filtered_submissions[submit_id]) == len(s["answers"])

    @pytest.mark.usefixtures("applet_one_lucy_reviewer")
    async def test_get_summary_activity_list_admin_with_role_reviewer_and_any_other_manager_role_can_view_summary(
        self, client: TestClient, applet_one: AppletFull, lucy: User, tom: User, tom_applet_subject: Subject
    ):
        client.login(lucy)
        resp = await client.get(
            self.summary_activities_url.format(applet_id=applet_one.id),
            query={"targetSubjectId": tom_applet_subject.id},
        )
        assert resp.status_code == http.HTTPStatus.OK

    @pytest.mark.usefixtures("applet_one_lucy_reviewer")
    @pytest.mark.usefixtures("applet_one_lucy_coordinator")
    async def test_get_summary_activity_list_role_reviewer_and_coordinator(
        self, client: TestClient, applet_one: AppletFull, lucy: User, tom: User, tom_applet_subject: Subject
    ):
        client.login(lucy)
        resp = await client.get(
            self.summary_activities_url.format(applet_id=applet_one.id),
            query={"targetSubjectId": tom_applet_subject.id},
        )
        assert resp.status_code == http.HTTPStatus.OK

    @pytest.mark.parametrize(
        "role,expected",
        (
            (Role.OWNER, http.HTTPStatus.OK),
            (Role.MANAGER, http.HTTPStatus.OK),
            (Role.REVIEWER, http.HTTPStatus.OK),
            (Role.EDITOR, http.HTTPStatus.FORBIDDEN),
            (Role.COORDINATOR, http.HTTPStatus.FORBIDDEN),
            (Role.RESPONDENT, http.HTTPStatus.FORBIDDEN),
        ),
    )
    async def test_access_to_activity_list(
        self, client, tom: User, user: User, session: AsyncSession, applet, role, expected
    ):
        client.login(tom)
        applet_id = applet.id

        access_service = UserAppletAccessService(session, tom.id, applet_id)
        await access_service.add_role(user.id, role)

        url = self.summary_activities_url.format(applet_id=f"{applet_id}")
        if role == Role.REVIEWER:
            subject = await SubjectsService(session, tom.id).create(
                SubjectCreate(
                    applet_id=applet_id,
                    creator_id=tom.id,
                    first_name="first_name",
                    last_name="last_name",
                    secret_user_id=f"{uuid.uuid4()}",
                )
            )
            assert subject.id
            await access_service.set_subjects_for_review(user.id, applet_id, [subject.id])
            url = f"{url}?targetSubjectId={subject.id}"
        client.login(user)
        response = await client.get(url)
        assert response.status_code == expected

    async def test_review_flows_one_answer_without_target_subject_id(
        self, mock_kiq_report, client, tom: User, applet_with_flow: AppletFull, tom_answer_activity_flow, session
    ):
        client.login(tom)
        url = self.review_flows_url.format(applet_id=applet_with_flow.id)

        response = await client.get(
            url,
            dict(
                createdDate=datetime.datetime.now(datetime.UTC).date(),
            ),
        )
        assert response.status_code == 422
        data = response.json()
        assert data["result"][0]["message"] == "Field required"
        assert data["result"][0]["path"] == ["query", "targetSubjectId"]

    async def test_flow_submission_not_completed(
        self, client, tom: User, applet_with_flow: AppletFull, tom_answer_activity_flow_not_completed
    ):
        client.login(tom)
        url = self.flow_submission_url.format(
            applet_id=applet_with_flow.id,
            flow_id=applet_with_flow.activity_flows[1].id,
            submit_id=tom_answer_activity_flow_not_completed.submit_id,
        )
        response = await client.get(url)
        assert response.status_code == 200
        data = response.json()
        assert "result" in data
        data = data["result"]
        assert set(data.keys()) == {"flow", "submission", "summary"}
        assert data["submission"]["isCompleted"] is False

    async def test_get_summary_activities_no_answer_no_empty_deleted_history(
        self, client: TestClient, tom: User, applet: AppletFull
    ):
        client.login(tom)

        response = await client.get(
            self.summary_activities_url.format(
                applet_id=str(applet.id),
            )
        )

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 1
        assert response.json()["result"][0]["name"] == applet.activities[0].name
        assert response.json()["result"][0]["id"] == str(applet.activities[0].id)
        assert not response.json()["result"][0]["isPerformanceTask"]
        assert not response.json()["result"][0]["hasAnswer"]

    async def test_activity_turned_into_assessment_not_included_in_list(
        self, client: TestClient, tom: User, applet__activity_turned_into_assessment: AppletFull
    ):
        client.login(tom)
        response = await client.get(
            self.summary_activities_url.format(
                applet_id=str(applet__activity_turned_into_assessment.id),
            )
        )

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 1
        assert response.json()["result"][0]["id"] == str(applet__activity_turned_into_assessment.activities[1].id)

    async def test_deleted_activity_without_answers_not_included_in_list(
        self, client: TestClient, tom: User, applet__deleted_activity_without_answers: AppletFull
    ):
        client.login(tom)
        response = await client.get(
            self.summary_activities_url.format(
                applet_id=str(applet__deleted_activity_without_answers.id),
            )
        )

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 1
        assert response.json()["result"][0]["id"] == str(applet__deleted_activity_without_answers.activities[0].id)

    async def test_deleted_flow_not_included_in_submission_list(
        self, client: TestClient, tom: User, applet__deleted_flow_without_answers: AppletFull
    ):
        client.login(tom)
        url = self.summary_activity_flows_url.format(applet_id=applet__deleted_flow_without_answers.id)
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert applet__deleted_flow_without_answers.activity_flows[0].id
        assert payload["count"] == 1
        assert payload["result"][0]["id"] == str(applet__deleted_flow_without_answers.activity_flows[0].id)

    async def test_summary_flow_list_order_completed_submissions_only(
        self, client, tom: User, applet_with_flow: AppletFull, tom_answer_activity_flow_not_completed
    ):
        client.login(tom)
        url = self.summary_activity_flows_url.format(applet_id=applet_with_flow.id)
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert "result" in payload
        for flow in payload["result"]:
            assert flow["hasAnswer"] is False

    async def test_summary_flow_list_order(
        self, client, tom: User, applet_with_flow: AppletFull, tom_answer_activity_flow_not_completed
    ):
        client.login(tom)
        url = self.summary_activity_flows_url.format(applet_id=applet_with_flow.id)
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()

        assert "result" in payload
        flows_order_expected = [str(flow.id) for flow in sorted(applet_with_flow.activity_flows, key=lambda x: x.order)]
        flows_order_actual = [flow["id"] for flow in payload["result"]]
        assert flows_order_actual == flows_order_expected

    async def test_summary_activity_flow_order_with_deleted_flows(
        self, client, tom: User, applet__with_deleted_and_order: tuple[AppletFull, list[uuid.UUID]]
    ):
        client.login(tom)
        applet_id = applet__with_deleted_and_order[0].id
        flow_order_expected = applet__with_deleted_and_order[1]
        url = self.summary_activity_flows_url.format(applet_id=str(applet_id))
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert payload
        assert len(payload["result"]) == 2
        flow_order_actual = [uuid.UUID(flow["id"]) for flow in payload["result"]]
        assert flow_order_expected == flow_order_actual

    async def test_summary_activity_order(self, client, tom: User, applet__with_ordered_activities: AppletFull):
        client.login(tom)
        applet_id = str(applet__with_ordered_activities.id)
        activities = applet__with_ordered_activities.activities
        response = await client.get(self.summary_activities_url.format(applet_id=applet_id))
        assert response.status_code == 200
        payload = response.json()
        expected_order_map = {str(a.id): a.order for a in activities}
        activity_ids = list(map(lambda x: x["id"], payload["result"]))
        assert payload
        for i in range(len(activity_ids)):
            activity_id = activity_ids[i]
            assert expected_order_map[activity_id] == i + 1

    async def test_summary_activity_order_with_deleted(
        self, client, tom: User, applet__with_deleted_activities_and_answers: AppletFull
    ):
        client.login(tom)
        applet_id = str(applet__with_deleted_activities_and_answers.id)
        activities = applet__with_deleted_activities_and_answers.activities
        response = await client.get(self.summary_activities_url.format(applet_id=applet_id))
        assert response.status_code == 200
        payload = response.json()
        assert payload
        activities_applet = sorted(activities, key=lambda x: x.order)
        activities_payload = payload["result"]
        # Validation actual activities sorted by activity.order
        for i in range(len(activities_applet)):
            activity_exp = activities[i]
            activity = activities_payload[i]
            assert str(activity_exp.id) == activity["id"]

        not_deleted_ids = [str(a.id) for a in activities_applet]
        deleted_activities = list(filter(lambda a: a["id"] not in not_deleted_ids, activities_payload))
        assert sorted(deleted_activities, key=lambda x: x["name"]) == deleted_activities

    async def test_applet_assessment_create_for_submission(
        self,
        client: TestClient,
        tom: User,
        session: AsyncSession,
        assessment_for_submission: AssessmentAnswerCreate,
        applet_with_reviewable_flow: AppletFull,
        assessment_submission_create: AssessmentAnswerCreate,
    ):
        assert assessment_submission_create.reviewed_flow_submit_id
        client.login(tom)
        applet_id = str(applet_with_reviewable_flow.id)
        flow_id = str(applet_with_reviewable_flow.activity_flows[0].id)
        submission_id = str(assessment_submission_create.reviewed_flow_submit_id)
        response = await client.post(
            self.assessment_submissions_url.format(applet_id=applet_id, flow_id=flow_id, submission_id=submission_id),
            data=assessment_submission_create,
        )
        assert response.status_code == http.HTTPStatus.CREATED
        answer = await AnswersCRUD(session).get_last_answer_in_flow(
            assessment_submission_create.reviewed_flow_submit_id
        )
        assert answer
        assessment_for_flow = await AnswerItemsCRUD(session).get_assessment(
            answer.id, tom.id, assessment_submission_create.reviewed_flow_submit_id
        )
        assert assessment_for_flow
        assert assessment_for_flow.reviewed_flow_submit_id == assessment_submission_create.reviewed_flow_submit_id

        assessment_for_act = await AnswerItemsCRUD(session).get_assessment(answer.id, tom.id)
        assert assessment_for_act
        assert assessment_for_act.reviewed_flow_submit_id is None

    async def test_applet_assessment_retrive_for_submission(
        self,
        client: TestClient,
        tom: User,
        session: AsyncSession,
        assessment_for_submission: AssessmentAnswerCreate,
        applet_with_reviewable_flow: AppletFull,
        assessment_submission_create: AssessmentAnswerCreate,
        submission_assessment_answer: AnswerItemSchema,
    ):
        assert assessment_submission_create.reviewed_flow_submit_id
        client.login(tom)
        applet_id = str(applet_with_reviewable_flow.id)
        submission_id = str(assessment_submission_create.reviewed_flow_submit_id)
        response = await client.get(
            self.assessment_submissions_retrieve_url.format(
                applet_id=applet_id,
                submission_id=submission_id,
            )
        )
        assert response.status_code == http.HTTPStatus.OK

    async def test_applet_assessment_retrive_for_submission_if_no_assessment_answer(
        self,
        client: TestClient,
        tom: User,
        session: AsyncSession,
        applet_with_reviewable_flow: AppletFull,
        assessment_submission_create: AssessmentAnswerCreate,
    ):
        assert assessment_submission_create.reviewed_flow_submit_id
        client.login(tom)
        applet_id = str(applet_with_reviewable_flow.id)
        submission_id = str(assessment_submission_create.reviewed_flow_submit_id)
        response = await client.get(
            self.assessment_submissions_retrieve_url.format(
                applet_id=applet_id,
                submission_id=submission_id,
            )
        )
        assert response.status_code == http.HTTPStatus.OK
        payload = response.json()
        assert payload["result"]["answer"] is None
        assert payload["result"]["items"] is not None

    async def test_applet_assessment_delete_for_submission(
        self,
        client: TestClient,
        tom: User,
        session: AsyncSession,
        assessment_for_submission: AssessmentAnswerCreate,
        applet_with_reviewable_flow: AppletFull,
        assessment_submission_create: AssessmentAnswerCreate,
        submission_assessment_answer: AnswerItemSchema,
    ):
        assert assessment_submission_create.reviewed_flow_submit_id
        client.login(tom)
        applet_id = str(applet_with_reviewable_flow.id)
        submission_id = str(assessment_submission_create.reviewed_flow_submit_id)
        response = await client.delete(
            self.assessment_submission_delete_url.format(
                applet_id=applet_id, submission_id=submission_id, assessment_id=submission_assessment_answer.id
            )
        )
        assert response.status_code == http.HTTPStatus.NO_CONTENT

    @pytest.mark.parametrize("user_fixture,exp_mine,exp_other", (("tom", 1, 0), ("lucy", 0, 1)))
    async def test_get_flow_submissions_review_count(
        self,
        client: TestClient,
        tom: User,
        session: AsyncSession,
        assessment_for_submission: AssessmentAnswerCreate,
        applet_with_reviewable_flow: AppletFull,
        assessment_submission_create: AssessmentAnswerCreate,
        submission_assessment_answer: AnswerItemSchema,
        lucy_manager_in_applet_with_reviewable_flow,
        request: FixtureRequest,
        user_fixture,
        exp_mine,
        exp_other,
    ):
        user: User = request.getfixturevalue(user_fixture)
        client.login(user)
        url = self.flow_submissions_url.format(
            applet_id=applet_with_reviewable_flow.id,
            flow_id=applet_with_reviewable_flow.activity_flows[0].id,
        )
        response = await client.get(url, dict(respondentId=str(tom.id)))
        assert response.status_code == 200
        data = response.json()
        assert data["result"]["submissions"][0]["reviewCount"]["mine"] == exp_mine
        assert data["result"]["submissions"][0]["reviewCount"]["other"] == exp_other

    async def test_add_submission_note(
        self,
        client: TestClient,
        tom: User,
        note_create_data: AnswerNote,
        applet_with_reviewable_flow: AppletFull,
        answers_reviewable_submission: list[AnswerSchema],
    ):
        client.login(tom)
        last_flow_answer: AnswerSchema = next(filter(lambda a: a.is_flow_completed, answers_reviewable_submission))

        response = await client.post(
            self.submission_notes_url.format(
                applet_id=applet_with_reviewable_flow.id,
                submission_id=last_flow_answer.submit_id,
                flow_id=applet_with_reviewable_flow.activity_flows[0].id,
            ),
            data=note_create_data,
        )

        assert response.status_code == http.HTTPStatus.CREATED, response.json()

        response = await client.get(
            self.submission_notes_url.format(
                applet_id=applet_with_reviewable_flow.id,
                submission_id=last_flow_answer.submit_id,
                flow_id=applet_with_reviewable_flow.activity_flows[0].id,
            )
        )

        assert response.status_code == http.HTTPStatus.OK, response.json()
        assert response.json()["count"] == 1
        note = response.json()["result"][0]
        assert note["note"] == note_create_data.note
        assert note["user"]["firstName"] == tom.first_name
        assert note["user"]["lastName"] == tom.last_name
        assert note["id"]
        assert note["createdAt"]

    async def test_edit_submission_note(
        self,
        client: TestClient,
        tom: User,
        submission_note: AnswerNoteSchema,
        applet_with_reviewable_flow: AppletFull,
        answers_reviewable_submission: list[AnswerSchema],
    ):
        client.login(tom)
        last_flow_answer: AnswerSchema = next(filter(lambda a: a.is_flow_completed, answers_reviewable_submission))
        note_new = submission_note.note + "new"
        response = await client.put(
            self.submission_note_detail_url.format(
                applet_id=applet_with_reviewable_flow.id,
                submission_id=last_flow_answer.submit_id,
                flow_id=applet_with_reviewable_flow.activity_flows[0].id,
                note_id=submission_note.id,
            ),
            dict(note=note_new),
        )
        assert response.status_code == http.HTTPStatus.OK

        response = await client.get(
            self.submission_notes_url.format(
                applet_id=applet_with_reviewable_flow.id,
                submission_id=last_flow_answer.submit_id,
                flow_id=applet_with_reviewable_flow.activity_flows[0].id,
            )
        )
        assert response.status_code == http.HTTPStatus.OK, response.json()
        assert response.json()["count"] == 1
        assert response.json()["result"][0]["note"] == note_new

    async def test_delete_submission_note(
        self,
        client: TestClient,
        tom: User,
        submission_note: AnswerNoteSchema,
        applet_with_reviewable_flow: AppletFull,
        submission_answer: AnswerSchema,
    ):
        client.login(tom)

        response = await client.delete(
            self.submission_note_detail_url.format(
                applet_id=applet_with_reviewable_flow.id,
                submission_id=submission_answer.submit_id,
                flow_id=applet_with_reviewable_flow.activity_flows[0].id,
                note_id=submission_note.id,
            )
        )

        assert response.status_code == http.HTTPStatus.NO_CONTENT

        response = await client.get(
            self.submission_notes_url.format(
                applet_id=applet_with_reviewable_flow.id,
                submission_id=submission_answer.submit_id,
                flow_id=applet_with_reviewable_flow.activity_flows[0].id,
            )
        )
        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["count"] == 0

    async def test_submission_get_export_data(
        self,
        client: TestClient,
        tom: User,
        session: AsyncSession,
        assessment_for_submission: AssessmentAnswerCreate,
        applet_with_reviewable_flow: AppletFull,
        assessment_submission_create: AssessmentAnswerCreate,
        submission_assessment_answer: AnswerItemSchema,
    ):
        client.login(tom)
        response = await client.get(
            self.applet_answers_export_url.format(applet_id=str(applet_with_reviewable_flow.id)),
        )
        assert response.status_code == http.HTTPStatus.OK
        data = response.json()
        assert data["result"]["answers"]
        assert next(filter(lambda answer: answer["reviewedFlowSubmitId"], data["result"]["answers"]))

    async def test_submission_get_reviews(
        self,
        client: TestClient,
        tom: User,
        session: AsyncSession,
        assessment_for_submission: AssessmentAnswerCreate,
        applet_with_reviewable_flow: AppletFull,
        assessment_submission_create: AssessmentAnswerCreate,
        submission_assessment_answer: AnswerItemSchema,
    ):
        client.login(tom)
        result = await client.get(
            self.submission_reviews_url.format(
                applet_id=applet_with_reviewable_flow.id,
                submission_id=assessment_submission_create.reviewed_flow_submit_id,
            )
        )
        assert result.status_code == 200
        payload = result.json()
        assert payload
        assert payload["count"] == 1

    @pytest.mark.usefixtures("mock_report_server_response", "answer")
    async def test_get_latest_flow_summary(
        self,
        client: TestClient,
        tom: User,
        applet_with_flow: AppletFull,
        tom_answer_activity_flow_multiple: AnswerSchema,
        tom_applet_with_flow_subject: Subject,
    ):
        client.login(tom)
        flow_id = applet_with_flow.activity_flows[0].id
        applet_id = applet_with_flow.id
        response = await client.post(
            self.latest_flow_report_url.format(
                applet_id=str(applet_id),
                flow_id=str(flow_id),
                subject_id=str(tom_applet_with_flow_subject.id),
            ),
        )
        assert response.status_code == http.HTTPStatus.OK
        assert response.content == b"pdf body"

    @pytest.mark.parametrize(
        "query,exp_count",
        (
            ({"emptyIdentifiers": True, "identifiers": ""}, 3),
            ({"emptyIdentifiers": False, "identifiers": ""}, 2),
            ({"emptyIdentifiers": False, "identifiers": "Ident1,Ident2"}, 2),
            ({"emptyIdentifiers": False, "identifiers": "Ident1"}, 1),
        ),
    )
    async def test_applet_activity_answers_empty_identifiers_filter(
        self,
        client: TestClient,
        tom: User,
        applet: AppletFull,
        answer_ident_series: list[AnswerSchema],
        query,
        exp_count,
    ):
        client.login(tom)
        activity_id = answer_ident_series[0].activity_history_id.split("_")[0]
        response = await client.get(
            self.activity_answers_url.format(
                applet_id=str(applet.id),
                activity_id=activity_id,
            ),
            query=query,
        )
        assert response.status_code == http.HTTPStatus.OK
        res = response.json()
        assert res["count"] == exp_count

    async def test_summary_get_identifiers_deleted_from_flow(
        self, client, session, tom: User, applet__with_deleted_and_order: tuple[AppletFull, list[uuid.UUID]]
    ):
        client.login(tom)
        applet_id = applet__with_deleted_and_order[0].id
        url = self.summary_activity_flows_url.format(applet_id=str(applet_id))
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert payload
        assert len(payload["result"]) == 2
        flow_ids = [uuid.UUID(flow["id"]) for flow in payload["result"]]
        deleted_flow_id = flow_ids[-1:][0]
        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_id)
        assert tom_subject
        identifier_url = self.flow_identifiers_url.format(applet_id=(applet_id), flow_id=str(deleted_flow_id))
        response = await client.get(identifier_url, dict(targetSubjectId=tom_subject.id))
        assert response.json()
        assert response.status_code == http.HTTPStatus.OK

    async def test_summary_get_versions_deleted_from_flow(
        self, client, session, tom: User, applet__with_deleted_and_order: tuple[AppletFull, list[uuid.UUID]]
    ):
        client.login(tom)
        applet_id = applet__with_deleted_and_order[0].id
        url = self.summary_activity_flows_url.format(applet_id=str(applet_id))
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert payload
        assert len(payload["result"]) == 2
        flow_ids = [uuid.UUID(flow["id"]) for flow in payload["result"]]
        deleted_flow_id = flow_ids[-1:][0]
        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_id)
        assert tom_subject
        response = await client.get(
            self.flow_versions_url.format(
                applet_id=applet_id,
                flow_id=deleted_flow_id,
            )
        )
        assert response.json()
        assert response.status_code == http.HTTPStatus.OK

    async def test_summary_submissions_fow_deleted_flow_with_answers(
        self, client, session, tom: User, applet__with_deleted_and_order: tuple[AppletFull, list[uuid.UUID]]
    ):
        client.login(tom)
        applet_id = applet__with_deleted_and_order[0].id
        url = self.summary_activity_flows_url.format(applet_id=str(applet_id))
        response = await client.get(url)
        assert response.status_code == 200
        payload = response.json()
        assert payload
        assert len(payload["result"]) == 2
        flow_ids = [uuid.UUID(flow["id"]) for flow in payload["result"]]
        deleted_flow_id = flow_ids[-1:][0]
        tom_subject = await SubjectsService(session, tom.id).get_by_user_and_applet(tom.id, applet_id)
        assert tom_subject
        response = await client.get(self.flow_submissions_url.format(applet_id=str(applet_id), flow_id=deleted_flow_id))
        assert response.json()
        assert response.status_code == http.HTTPStatus.OK

    async def test_validate_multiinformant_assessment_success(
        self, client, tom: User, applet_one: AppletFull, session: AsyncSession
    ):
        client.login(tom)

        subject_service = SubjectsService(session, tom.id)

        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_one.id)

        url = (
            f"{url}?targetSubjectId={target_subject.id}&sourceSubjectId={source_subject.id}"
            f"&activityOrFlowId={applet_one.activities[0].id}"
        )

        response = await client.get(url)

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"]["valid"] is True

    async def test_validate_multiinformant_assessment_success_with_flow(
        self, client, tom: User, applet_with_flow: AppletFull, session: AsyncSession
    ):
        client.login(tom)

        subject_service = SubjectsService(session, tom.id)

        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_with_flow.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_with_flow.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_with_flow.id)

        url = (
            f"{url}?targetSubjectId={target_subject.id}&sourceSubjectId={source_subject.id}"
            f"&activityOrFlowId={applet_with_flow.activity_flows[0].id}"
        )

        response = await client.get(url)

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"]["valid"] is True

    async def test_validat_multiinformant_assessment_fail_not_manager(
        self, client, applet_with_flow, session: AsyncSession, lucy: User, tom: User, applet_one: AppletFull
    ):
        subject_service = SubjectsService(session, tom.id)

        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_with_flow.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_with_flow.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        client.login(lucy)

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_one.id)
        url = (
            f"{url}?targetSubjectId={target_subject.id}&sourceSubjectId={source_subject.id}"
            f"&activityOrFlowId={applet_one.activities[0].id}"
        )
        response = await client.get(url)

        assert response.status_code == http.HTTPStatus.FORBIDDEN

    async def test_validate_multiinformant_assessment_fail_no_applet(
        self, client, session: AsyncSession, applet_one: AppletFull, lucy: User
    ):
        client.login(lucy)
        subject_service = SubjectsService(session, lucy.id)

        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=lucy.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=lucy.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        url = self.multiinformat_assessment_validate_url.format(applet_id=uuid.uuid4())
        url = (
            f"{url}?targetSubjectId={target_subject.id}&sourceSubjectId={source_subject.id}"
            f"&activityOrFlowId={applet_one.activities[0].id}"
        )

        response = await client.get(url)

        assert response.status_code == http.HTTPStatus.NOT_FOUND

    async def test_validate_multiinformant_assessment_success_no_params(
        self, client, tom: User, applet_one: AppletFull
    ):
        client.login(tom)

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_one.id)

        response = await client.get(url)

        assert response.status_code == http.HTTPStatus.UNPROCESSABLE_ENTITY
        assert response.json()["result"][0]["message"] == "Field required"

    async def test_validate_multiinformant_assessment_fail_source_subject_not_found(
        self, client, tom: User, applet_one: AppletFull, applet_two: AppletFull, session: AsyncSession
    ):
        client.login(tom)

        subject_service = SubjectsService(session, tom.id)

        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_one.id)
        url = (
            f"{url}?targetSubjectId={target_subject.id}&sourceSubjectId={uuid.uuid4()}"
            f"&activityOrFlowId={applet_one.activities[0].id}"
        )
        response = await client.get(url)

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"]["message"] == "Source subject not found"
        assert response.json()["result"]["code"] == "invalid_source_subject"

    async def test_validate_multiinformant_assessment_fail_target_subject_not_found(
        self, client, tom: User, applet_one: AppletFull, applet_two: AppletFull, session: AsyncSession
    ):
        client.login(tom)

        subject_service = SubjectsService(session, tom.id)

        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_one.id)
        url = (
            f"{url}?targetSubjectId={uuid.uuid4()}&sourceSubjectId={source_subject.id}"
            f"&activityOrFlowId={applet_one.activities[0].id}"
        )
        response = await client.get(url)

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"]["message"] == "Target subject not found"
        assert response.json()["result"]["code"] == "invalid_target_subject"

    async def test_validate_multiinformant_assessment_fail_temporary_relation_expired(
        self,
        client,
        sam: User,
        tom: User,
        applet_one: AppletFull,
        session: AsyncSession,
        applet_one_sam_respondent,
        applet_one_sam_subject,
    ):
        client.login(sam)

        subject_service = SubjectsService(session, sam.id)

        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        # create a relation between respondent and source
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=source_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() - datetime.timedelta(days=1)).isoformat(),
            },
        )
        # create a relation between respondent and target
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=target_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() - datetime.timedelta(days=1)).isoformat(),
            },
        )

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_one.id)
        url = (
            f"{url}?targetSubjectId={target_subject.id}&sourceSubjectId={source_subject.id}"
            f"&activityOrFlowId={applet_one.activities[0].id}"
        )
        response = await client.get(url)

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"]["message"] == "Subject relation not found"
        assert response.json()["result"]["code"] == "no_access_to_applet"

    async def test_validate_multiinformant_assessment_success_temporary_relation_not_expired(
        self,
        client,
        sam: User,
        tom: User,
        applet_one: AppletFull,
        session: AsyncSession,
        applet_one_sam_respondent,
        applet_one_sam_subject,
    ):
        client.login(sam)

        subject_service = SubjectsService(session, sam.id)

        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        # create a relation between respondent and source
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=source_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() + datetime.timedelta(days=1)).isoformat(),
            },
        )
        # create a relation between respondent and target
        await subject_service.create_relation(
            relation="take-now",
            source_subject_id=applet_one_sam_subject.id,
            subject_id=target_subject.id,
            meta={
                "expiresAt": (datetime.datetime.now() + datetime.timedelta(days=1)).isoformat(),
            },
        )

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_one.id)
        url = (
            f"{url}?targetSubjectId={target_subject.id}&sourceSubjectId={source_subject.id}"
            f"&activityOrFlowId={applet_one.activities[0].id}"
        )
        # activity_or_flow_id
        response = await client.get(url)
        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"]["valid"] is True

    async def test_validate_multiinformant_assessment_success_permanent_non_take_now(
        self,
        client,
        sam: User,
        tom: User,
        applet_one: AppletFull,
        session: AsyncSession,
        applet_one_sam_respondent,
        applet_one_sam_subject,
    ):
        client.login(sam)

        subject_service = SubjectsService(session, sam.id)

        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        # create a relation between respondent and source
        await subject_service.create_relation(
            relation="father", source_subject_id=applet_one_sam_subject.id, subject_id=source_subject.id
        )
        # create a relation between respondent and target
        await subject_service.create_relation(
            relation="father", source_subject_id=applet_one_sam_subject.id, subject_id=target_subject.id
        )

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_one.id)
        url = (
            f"{url}?targetSubjectId={target_subject.id}&sourceSubjectId={source_subject.id}"
            f"&activityOrFlowId={applet_one.activities[0].id}"
        )

        response = await client.get(url)
        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"]["valid"] is True

    async def test_validate_multiinformant_assessment_fail_no_permissions(
        self,
        client,
        lucy: User,
        sam: User,
        tom: User,
        session: AsyncSession,
        applet_one: AppletFull,
        applet_one_lucy_manager: AppletFull,
    ):
        client.login(lucy)
        subject_service = SubjectsService(session, sam.id)

        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )
        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_one_lucy_manager.id)
        url = (
            f"{url}?targetSubjectId={target_subject.id}&sourceSubjectId={source_subject.id}"
            f"&activityOrFlowId={applet_one_lucy_manager.activities[0].id}"
        )

        response = await client.get(url)

        assert response.status_code == http.HTTPStatus.FORBIDDEN

    async def test_validate_multiinformant_assessment_fail_no_activity(
        self, client, tom: User, applet_one: AppletFull, session: AsyncSession
    ):
        client.login(tom)

        subject_service = SubjectsService(session, tom.id)

        source_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="source",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        target_subject = await subject_service.create(
            SubjectCreate(
                applet_id=applet_one.id,
                creator_id=tom.id,
                first_name="target",
                last_name="subject",
                secret_user_id=f"{uuid.uuid4()}",
            )
        )

        url = self.multiinformat_assessment_validate_url.format(applet_id=applet_one.id)

        url = (
            f"{url}?targetSubjectId={target_subject.id}&sourceSubjectId={source_subject.id}"
            f"&activityOrFlowId={uuid.uuid4()}"
        )

        response = await client.get(url)

        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"]["valid"] is False
        assert response.json()["result"]["code"] == "invalid_activity_or_flow_id"

    async def test_get_applet_latest_submissions(
        self,
        client,
        tom: User,
        applet: AppletFull,
        answer_shell_account_target: dict,
    ):
        client.login(tom)

        response = await client.get(self.applet_submissions_list_url.format(applet_id=applet.id))

        assert response.status_code == 200, response.json()
        data = response.json()
        assert data["submissionsCount"] == 1
        assert data["participantsCount"] == 2
        assert len(data["submissions"]) == data["submissionsCount"]
        for s in data["submissions"]:
            assert s["targetSubjectId"] == str(answer_shell_account_target["target_subject_id"])
            assert s["targetSubjectTag"] == answer_shell_account_target["target_subject_tag"]
            assert s["targetNickname"] == answer_shell_account_target["target_nickname"]
            assert s["targetSecretUserId"] == str(answer_shell_account_target["target_secret_user_id"])
            assert s["respondentSubjectId"] == str(answer_shell_account_target["respondent_subject_id"])
            assert s["respondentSubjectTag"] == answer_shell_account_target["respondent_subject_tag"]
            assert s["respondentNickname"] == answer_shell_account_target["respondent_nickname"]
            assert s["respondentSecretUserId"] == str(answer_shell_account_target["respondent_secret_user_id"])
            assert s["sourceSubjectId"] == str(answer_shell_account_target["source_subject_id"])
            assert s["sourceSubjectTag"] == answer_shell_account_target["source_subject_tag"]
            assert s["sourceNickname"] == answer_shell_account_target["source_nickname"]
            assert s["sourceSecretUserId"] == str(answer_shell_account_target["source_secret_user_id"])
            assert s["activityName"] is not None
            assert s["activityId"] is not None

    async def test_get_applet_latest_submissions_with_deleted_subjects(
        self,
        client,
        tom: User,
        applet: AppletFull,
        answer_shell_account_target: dict,
        session: AsyncSession,
    ):
        service = SubjectsService(session, tom.id)
        await service.delete(answer_shell_account_target["target_subject_id"])
        await service.delete(answer_shell_account_target["respondent_subject_id"])
        await service.delete(answer_shell_account_target["source_subject_id"])

        client.login(tom)

        response = await client.get(self.applet_submissions_list_url.format(applet_id=applet.id))

        assert response.status_code == 200, response.json()
        data = response.json()
        assert data["submissionsCount"] == 1
        assert len(data["submissions"]) == data["submissionsCount"]
        assert data["participantsCount"] == 2
        for s in data["submissions"]:
            assert s["targetSubjectId"] == str(answer_shell_account_target["target_subject_id"])
            assert s["targetSubjectTag"] == answer_shell_account_target["target_subject_tag"]
            assert s["targetNickname"] == answer_shell_account_target["target_nickname"]
            assert s["targetSecretUserId"] == str(answer_shell_account_target["target_secret_user_id"])
            assert s["respondentSubjectId"] == str(answer_shell_account_target["respondent_subject_id"])
            assert s["respondentSubjectTag"] == answer_shell_account_target["respondent_subject_tag"]
            assert s["respondentNickname"] == answer_shell_account_target["respondent_nickname"]
            assert s["respondentSecretUserId"] == str(answer_shell_account_target["respondent_secret_user_id"])
            assert s["sourceSubjectId"] == str(answer_shell_account_target["source_subject_id"])
            assert s["sourceSubjectTag"] == answer_shell_account_target["source_subject_tag"]
            assert s["sourceNickname"] == answer_shell_account_target["source_nickname"]
            assert s["sourceSecretUserId"] == str(answer_shell_account_target["source_secret_user_id"])
            assert s["activityName"] is not None
            assert s["activityId"] is not None

    @pytest.mark.usefixtures("applet_lucy_respondent")
    async def test_get_applet_latest_submissions_pagination(
        self,
        client,
        tom: User,
        applet: AppletFull,
        answer_shell_account_target: dict,
        answer: AnswerSchema,
        lucy_answer: AnswerSchema,
    ):
        client.login(tom)

        url = self.applet_submissions_list_url.format(applet_id=applet.id)
        url = f"{url}?page=1&limit=2"

        response = await client.get(url)

        assert response.status_code == 200
        data = response.json()
        assert data["submissionsCount"] == 3
        assert data["participantsCount"] == 3
        assert len(data["submissions"]) == 2

    @pytest.mark.usefixtures("applet_lucy_respondent")
    async def test_get_applet_latest_submissions_with_flow(
        self,
        client,
        tom: User,
        applet_with_flow: AppletFull,
        tom_answer_activity_flow,
    ):
        client.login(tom)

        url = self.applet_submissions_list_url.format(applet_id=applet_with_flow.id)

        response = await client.get(url)

        assert response.status_code == 200
        data = response.json()
        assert data["submissionsCount"] == 1
        assert data["participantsCount"] == 1
        assert len(data["submissions"]) == 1

    async def test_get_applet_latest_submissions_permissions(
        self,
        client,
        user: User,
        applet: AppletFull,
    ):
        client.login(user)

        url = self.applet_submissions_list_url.format(applet_id=applet.id)

        response = await client.get(url)

        assert response.status_code == 403

    @pytest.mark.asyncio
    async def test_applet_ehr_data_endpoint(
        self, client, session, tom, tom_answer_activity_flow, tom_answer_activity_no_flow
    ):
        # Create EHR record
        answer_ehr = AnswerEHR(
            submit_id=tom_answer_activity_no_flow.submit_id,
            ehr_ingestion_status=EHRIngestionStatus.COMPLETED,
            ehr_storage_uri="fake/ehr/storage/uri",
            activity_id=uuid.UUID(tom_answer_activity_no_flow.activity_history_id.split("_")[0]),
        )
        await AnswersEHRCRUD(session=session).upsert(answer_ehr)

        answer_ehr_flow = AnswerEHR(
            submit_id=tom_answer_activity_flow.submit_id,
            ehr_ingestion_status=EHRIngestionStatus.COMPLETED,
            ehr_storage_uri="fake/ehr/storage/uri-flow",
            activity_id=uuid.UUID(tom_answer_activity_flow.activity_history_id.split("_")[0]),
        )

        await AnswersEHRCRUD(session=session).upsert(answer_ehr_flow)

        file_names = []

        def _mock_download_ehr_zip(storage_path, data, file_buffer):
            file_buffer.write(b"mocked EHR zip data")
            file_buffer.seek(0)

            file_name = EHRStorage.ehr_zip_filename(data)
            file_names.append(file_name)

            return file_name

        with patch(
            "apps.integrations.oneup_health.service.ehr_storage.EHRStorage.download_ehr_zip"
        ) as download_ehr_zip:
            download_ehr_zip.side_effect = _mock_download_ehr_zip

            client.login(tom)

            # Request EHR data
            response = await client.get(
                self.applet_ehr_answers_export_url.format(applet_id=tom_answer_activity_flow.applet_id)
            )
            assert response.status_code == 200
            assert response.headers["Content-Type"] == "application/zip"
            assert response.headers["Content-Disposition"] == "attachment; filename=EHR.zip"

            response_body = response.read()
            with zipfile.ZipFile(io.BytesIO(response_body), "r") as zip_file:
                file_list = zip_file.namelist()
                assert len(file_list) == 2
                assert file_list == file_names

    @pytest.mark.asyncio
    async def test_applet_ehr_data_endpoint_filtering_by_flow(
        self, client, session, tom, tom_answer_activity_flow, tom_answer_activity_no_flow
    ):
        # Create EHR record
        answer_ehr = AnswerEHR(
            submit_id=tom_answer_activity_no_flow.submit_id,
            ehr_ingestion_status=EHRIngestionStatus.COMPLETED,
            ehr_storage_uri="fake/ehr/storage/uri",
            activity_id=uuid.UUID(tom_answer_activity_no_flow.activity_history_id.split("_")[0]),
        )
        await AnswersEHRCRUD(session=session).upsert(answer_ehr)

        answer_ehr_flow = AnswerEHR(
            submit_id=tom_answer_activity_flow.submit_id,
            ehr_ingestion_status=EHRIngestionStatus.COMPLETED,
            ehr_storage_uri="fake/ehr/storage/uri-flow",
            activity_id=uuid.UUID(tom_answer_activity_flow.activity_history_id.split("_")[0]),
        )

        await AnswersEHRCRUD(session=session).upsert(answer_ehr_flow)

        file_names = []

        def _mock_download_ehr_zip(storage_path, data, file_buffer):
            file_buffer.write(b"mocked EHR zip data")
            file_buffer.seek(0)

            file_name = EHRStorage.ehr_zip_filename(data)
            file_names.append(file_name)

            return file_name

        with patch(
            "apps.integrations.oneup_health.service.ehr_storage.EHRStorage.download_ehr_zip"
        ) as download_ehr_zip:
            download_ehr_zip.side_effect = _mock_download_ehr_zip

            client.login(tom)

            # Request EHR data
            response = await client.get(
                self.applet_ehr_answers_export_url.format(applet_id=tom_answer_activity_flow.applet_id),
                query={"flowIds": tom_answer_activity_flow.flow_history_id.split("_")[0]},
            )
            assert response.status_code == 200
            assert response.headers["Content-Type"] == "application/zip"
            assert response.headers["Content-Disposition"] == "attachment; filename=EHR.zip"

            response_body = response.read()
            with zipfile.ZipFile(io.BytesIO(response_body), "r") as zip_file:
                file_list = zip_file.namelist()
                assert len(file_list) == 1
                assert file_list == file_names
                assert str(tom_answer_activity_flow.submit_id) in file_names[0]

    @pytest.mark.parametrize(
        "user_fixture,role",
        (
            ("tom", Role.OWNER),
            ("bob", Role.REVIEWER),
        ),
    )
    async def test_applet_ehr_data_endpoint_reviewer(
        self,
        client,
        session,
        tom,
        bob_reviewer_in_applet_with_reviewable_activity,
        lucy_answer_on_reviewable_applet,
        tom_answer_on_reviewable_applet,
        user_fixture,
        role,
        request,
    ):
        # Create EHR record
        answer_ehr = AnswerEHR(
            submit_id=lucy_answer_on_reviewable_applet.submit_id,
            ehr_ingestion_status=EHRIngestionStatus.COMPLETED,
            ehr_storage_uri="fake/ehr/storage/uri",
            activity_id=uuid.UUID(lucy_answer_on_reviewable_applet.activity_history_id.split("_")[0]),
        )
        await AnswersEHRCRUD(session=session).upsert(answer_ehr)

        # Create EHR record
        answer_ehr = AnswerEHR(
            submit_id=tom_answer_on_reviewable_applet.submit_id,
            ehr_ingestion_status=EHRIngestionStatus.COMPLETED,
            ehr_storage_uri="tom/fake/ehr/storage/uri",
            activity_id=uuid.UUID(tom_answer_on_reviewable_applet.activity_history_id.split("_")[0]),
        )
        await AnswersEHRCRUD(session=session).upsert(answer_ehr)

        file_names = []

        def _mock_download_ehr_zip(storage_path, data, file_buffer):
            file_buffer.write(b"mocked EHR zip data")
            file_buffer.seek(0)

            file_name = EHRStorage.ehr_zip_filename(data)
            file_names.append(file_name)

            return file_name

        with patch(
            "apps.integrations.oneup_health.service.ehr_storage.EHRStorage.download_ehr_zip"
        ) as download_ehr_zip:
            download_ehr_zip.side_effect = _mock_download_ehr_zip

            login_user = request.getfixturevalue(user_fixture)
            client.login(login_user)

            # Request EHR data
            response = await client.get(
                self.applet_ehr_answers_export_url.format(applet_id=lucy_answer_on_reviewable_applet.applet_id)
            )
            assert response.status_code == 200
            assert response.headers["Content-Type"] == "application/zip"
            assert response.headers["Content-Disposition"] == "attachment; filename=EHR.zip"

            response_body = response.read()
            with zipfile.ZipFile(io.BytesIO(response_body), "r") as zip_file:
                file_list = zip_file.namelist()
                if role == Role.REVIEWER:
                    assert len(file_list) == 1
                    assert file_list == file_names
                    assert str(tom_answer_on_reviewable_applet.submit_id) in file_names[0]
                else:
                    assert len(file_list) == 2
                    assert file_list == file_names
                    assert str(tom_answer_on_reviewable_applet.submit_id) in file_names[0]
                    assert str(lucy_answer_on_reviewable_applet.submit_id) in file_names[1]

    @pytest.mark.asyncio
    async def test_applet_ehr_data_endpoint_without_ehr(self, client, session, tom, tom_answer):
        # Create EHR record
        activity_id = uuid.UUID(tom_answer.activity_history_id.split("_")[0])
        answer_ehr = AnswerEHR(
            submit_id=tom_answer.submit_id,
            ehr_ingestion_status=EHRIngestionStatus.IN_PROGRESS,
            activity_id=activity_id,
        )
        await AnswersEHRCRUD(session=session).upsert(answer_ehr)

        client.login(tom)

        # Request EHR data
        response = await client.get(self.applet_ehr_answers_export_url.format(applet_id=tom_answer.applet_id))
        assert response.status_code == HTTPStatus.NO_CONTENT

    @pytest.mark.asyncio
    async def test_include_ehr_parameter_in_data_endpoint(
        self,
        client,
        session,
        tom: User,
        tom_answer: AnswerSchema,
    ):
        # Create EHR record
        answer_ehr = AnswerEHR(
            submit_id=tom_answer.submit_id,
            ehr_ingestion_status=EHRIngestionStatus.COMPLETED,
            ehr_storage_uri="fake/ehr/storage/uri",
            activity_id=uuid.UUID(tom_answer.activity_history_id.split("_")[0]),
        )
        await AnswersEHRCRUD(session=session).upsert(answer_ehr)

        client.login(tom)

        # 1. Without include_ehr param
        response = await client.get(self.applet_answers_export_url.format(applet_id=tom_answer.applet_id))
        assert response.status_code == HTTPStatus.OK

        results = response.json()["result"]

        assert results["answers"][0]["ehrDataFile"] is None

        # 2. With include_ehr param
        response = await client.get(
            f"{self.applet_answers_export_url.format(applet_id=tom_answer.applet_id)}",
            query={"includeEhr": True},
        )
        assert response.status_code == HTTPStatus.OK
        results = response.json()["result"]

        _answer = results["answers"][0]

        activity_id = tom_answer.activity_history_id.split("_")[0]

        filename = EHRStorage.ehr_zip_filename(
            data=EHRData(
                target_subject_id=tom_answer.target_subject_id,
                activity_id=uuid.UUID(activity_id),
                submit_id=tom_answer.submit_id,
                date=tom_answer.created_at,
                user_id=tom.id,
            )
        )

        assert _answer["ehrDataFile"] == filename

    @pytest.mark.parametrize("filter_by_version", [False, True])
    @pytest.mark.asyncio
    async def test_applets_completions_empty_version_map(
        self,
        client: TestClient,
        olive: User,
        filter_by_version: bool,
    ):
        """
        Use Olive with no assignments and expect an empty completions list.
        """
        client.login(olive)
        response = await client.get(
            url=self.applets_answers_completions_url,
            query={"fromDate": "2023-01-01", "filter_by_version": filter_by_version},
        )
        assert response.status_code == http.HTTPStatus.OK
        assert response.json()["result"] == []

    @pytest.mark.asyncio
    async def test_applet_completions_invalid_applet_id(
        self,
        client: TestClient,
        olive: User,
    ):
        """Check that requesting a bad applet ID returns NOT_FOUND."""
        client.login(olive)
        temporary_applet_id = str(uuid.uuid4())
        response = await client.get(
            self.applet_answers_completions_url.format(applet_id=temporary_applet_id),
            query={"fromDate": "2023-01-01", "version": "1.0.0"},
        )
        assert response.status_code == http.HTTPStatus.NOT_FOUND

    @pytest.mark.parametrize("use_version", [False, True])
    @pytest.mark.parametrize("include_in_progress", [False, True])
    async def test_applet_completions(
        self,
        client: TestClient,
        olive: User,
        olive_answer_and_create: tuple[AnswerSchema, AppletAnswerCreate],
        use_version: bool,
        include_in_progress: bool,
    ):
        """Validate per‑applet completions for Olive."""
        olive_answer, olive_answer_create = olive_answer_and_create
        client.login(olive)

        # Ensure date/time fields are cast correctly (mirrors original test)
        olive_answer_create.answer.local_end_date = cast(datetime.date, olive_answer_create.answer.local_end_date)
        olive_answer_create.answer.local_end_time = cast(datetime.time, olive_answer_create.answer.local_end_time)

        params = {"fromDate": olive_answer_create.answer.local_end_date.isoformat()}
        if use_version:
            params["version"] = olive_answer.version
        if include_in_progress:
            params["includeInProgress"] = "true"

        response = await client.get(
            self.applet_answers_completions_url.format(applet_id=str(olive_answer.applet_id)),
            params,
        )
        assert response.status_code == http.HTTPStatus.OK
        data = response.json()["result"]
        assert set(data.keys()) == {"id", "version", "activities", "activityFlows"}
        assert len(data["activities"]) == 1
        activity = data["activities"][0]
        assert set(activity.keys()) == {
            "id",
            "answerId",
            "submitId",
            "version",
            "targetSubjectId",
            "scheduledEventId",
            "localEndDate",
            "localEndTime",
            "startTime",
            "endTime",
            "scheduledTime",
            "isFlowCompleted",
            "activityFlowOrder",
        }
        assert activity["answerId"] == str(olive_answer.id)
        assert activity["version"] == olive_answer.version
        assert activity["scheduledEventId"] == olive_answer_create.answer.scheduled_event_id
        assert activity["localEndDate"] == olive_answer_create.answer.local_end_date.isoformat()
        assert activity["localEndTime"] == str(olive_answer_create.answer.local_end_time)
        assert activity["isFlowCompleted"] is None
        assert activity["activityFlowOrder"] is None
        assert activity["scheduledTime"] is None  # the fixture's answer was sent with no scheduled time

    async def test_applet_completions_return_the_scheduled_time_sent_with_the_answer(
        self,
        client: TestClient,
        session: AsyncSession,
        olive: User,
        tom: User,
        answer_create: AppletAnswerCreate,
    ):
        """The window's open instant the app sent comes back as sent: with the event, the window's identity."""
        scheduled = datetime.datetime(2026, 12, 7, 12, 30)
        answer_create.answer.scheduled_time = scheduled
        await UserAppletAccessService(session, tom.id, answer_create.applet_id).add_role(olive.id, Role.RESPONDENT)
        await AnswerService(session, olive.id).create_answer(answer_create)
        client.login(olive)

        local_end_date = cast(datetime.date, answer_create.answer.local_end_date)
        response = await client.get(
            self.applet_answers_completions_url.format(applet_id=str(answer_create.applet_id)),
            {"fromDate": local_end_date.isoformat()},
        )

        assert response.status_code == http.HTTPStatus.OK
        (activity,) = response.json()["result"]["activities"]
        assert activity["scheduledTime"] == int(scheduled.replace(tzinfo=datetime.UTC).timestamp() * 1000)

    @pytest.mark.parametrize("use_version", [False, True])
    @pytest.mark.parametrize("include_in_progress", [False, True])
    async def test_applet_completions_with_flow(
        self,
        client: TestClient,
        olive: User,
        applet_with_flow: AppletFull,
        olive_assigned_applet_with_flow_three_answers: tuple,
        use_version: bool,
        include_in_progress: bool,
    ):
        """
        Validate per-applet completions for Olive with flow answers.

        - Completed flows are always returned
        - In-progress flows are only returned when includeInProgress=true
        - Standalone activities are always returned
        """
        (
            completed_flow_answer,
            completed_flow_answer_create,
            in_progress_flow_answer,
            in_progress_flow_answer_create,
            standalone_answer,
            standalone_answer_create,
        ) = olive_assigned_applet_with_flow_three_answers

        client.login(olive)

        params: dict = {"fromDate": completed_flow_answer_create.answer.local_end_date.isoformat()}
        if use_version:
            params["version"] = applet_with_flow.version
        if include_in_progress:
            params["includeInProgress"] = "true"

        response = await client.get(
            self.applet_answers_completions_url.format(applet_id=str(applet_with_flow.id)),
            params,
        )
        assert response.status_code == http.HTTPStatus.OK
        data = response.json()["result"]

        # Flow answers depend on include_in_progress
        if include_in_progress:
            assert len(data["activityFlows"]) == 2
            assert {activity["answerId"] for activity in data["activityFlows"]} == {
                str(completed_flow_answer.id),
                str(in_progress_flow_answer.id),
            }
        else:
            assert len(data["activityFlows"]) == 1
            assert data["activityFlows"][0]["answerId"] == str(completed_flow_answer.id)
        for activity in data["activityFlows"]:
            if activity["answerId"] == str(completed_flow_answer.id):
                assert activity["isFlowCompleted"] is True
                assert activity["activityFlowOrder"] == 1
            elif activity["answerId"] == str(in_progress_flow_answer.id):
                assert activity["isFlowCompleted"] is False
                assert activity["activityFlowOrder"] == 1

        # Standalone activity should always be returned
        assert len(data["activities"]) == 1
        activity = data["activities"][0]
        assert activity["answerId"] == str(standalone_answer.id)
        assert activity["isFlowCompleted"] is None
        assert activity["activityFlowOrder"] is None

    @pytest.mark.parametrize("filter_by_version", [False, True])
    @pytest.mark.parametrize("include_in_progress", [False, True])
    async def test_applets_completions(
        self,
        client: TestClient,
        olive: User,
        olive_assigned_three_applets_one_answer: tuple[AnswerSchema, AppletAnswerCreate],
        filter_by_version: bool,
        include_in_progress: bool,
    ):
        """
        Aggregate completions for Olive across three applets: one with an answer and two without.
        """
        olive_answer, olive_answer_create = olive_assigned_three_applets_one_answer
        client.login(olive)

        olive_answer_create.answer.local_end_date = cast(datetime.date, olive_answer_create.answer.local_end_date)
        olive_answer_create.answer.local_end_time = cast(datetime.time, olive_answer_create.answer.local_end_time)

        query_params = {"fromDate": olive_answer_create.answer.local_end_date.isoformat()}
        if filter_by_version:
            query_params["filter_by_version"] = "true"
        if include_in_progress:
            query_params["includeInProgress"] = "true"

        response = await client.get(
            url=self.applets_answers_completions_url,
            query=query_params,
        )
        assert response.status_code == http.HTTPStatus.OK
        data = response.json()["result"]

        # Still expecting the same 3 applets in the response structure
        # This test setup seeds three applets in total:
        # - One applet has a submitted answer and is expected to return non-empty
        #   'activities' and 'activityFlows' in the completions response.
        # - The other two applets are included in the test data but have no answers,
        #   so their 'activities' and 'activityFlows' should be empty.
        assert len(data) == 3
        applet_with_answer = next(i for i in data if i["id"] == str(olive_answer.applet_id))
        assert applet_with_answer["version"] == (olive_answer.version if filter_by_version else None)
        assert len(applet_with_answer["activities"]) == 1

        activity_data = applet_with_answer["activities"][0]
        assert set(activity_data.keys()) == {
            "id",
            "answerId",
            "submitId",
            "version",
            "targetSubjectId",
            "scheduledEventId",
            "localEndDate",
            "localEndTime",
            "startTime",
            "endTime",
            "scheduledTime",
            "isFlowCompleted",
            "activityFlowOrder",
        }
        assert activity_data["answerId"] == str(olive_answer.id)
        assert activity_data["version"] == olive_answer.version
        assert activity_data["scheduledEventId"] == olive_answer_create.answer.scheduled_event_id
        assert activity_data["localEndDate"] == olive_answer_create.answer.local_end_date.isoformat()
        assert activity_data["localEndTime"] == str(olive_answer_create.answer.local_end_time)
        assert activity_data["isFlowCompleted"] is None
        assert activity_data["activityFlowOrder"] is None
        assert activity_data["scheduledTime"] is None

        for applet_data in data:
            if applet_data["id"] != str(olive_answer.applet_id):
                assert not applet_data["activities"]
                assert not applet_data["activityFlows"]

    @pytest.mark.parametrize("filter_by_version", [False, True])
    @pytest.mark.parametrize("include_in_progress", [False, True])
    async def test_applets_completions_with_flow(
        self,
        client: TestClient,
        olive: User,
        applet_with_flow: AppletFull,
        olive_assigned_applet_with_flow_three_answers: tuple,
        filter_by_version: bool,
        include_in_progress: bool,
    ):
        """
        Aggregate completions for Olive with flow answers.

        - Completed flows are always returned
        - In-progress flows are only returned when includeInProgress=true
        - Standalone activities are always returned
        """
        (
            completed_flow_answer,
            completed_flow_answer_create,
            in_progress_flow_answer,
            in_progress_flow_answer_create,
            standalone_answer,
            standalone_answer_create,
        ) = olive_assigned_applet_with_flow_three_answers

        client.login(olive)

        query_params: dict = {"fromDate": completed_flow_answer_create.answer.local_end_date.isoformat()}
        if filter_by_version:
            query_params["filterByVersion"] = "true"
        if include_in_progress:
            query_params["includeInProgress"] = "true"

        response = await client.get(
            url=self.applets_answers_completions_url,
            query=query_params,
        )
        assert response.status_code == http.HTTPStatus.OK
        data = response.json()["result"]

        # Find the applet_with_flow in results
        assert len(data) == 1
        applet_data = next(i for i in data if i["id"] == str(completed_flow_answer.applet_id))
        assert applet_data is not None

        # Flow answers depend on include_in_progress
        if include_in_progress:
            assert len(applet_data["activityFlows"]) == 2
            assert {activity["answerId"] for activity in applet_data["activityFlows"]} == {
                str(completed_flow_answer.id),
                str(in_progress_flow_answer.id),
            }
        else:
            assert len(applet_data["activityFlows"]) == 1
            assert applet_data["activityFlows"][0]["answerId"] == str(completed_flow_answer.id)
        for activity in applet_data["activityFlows"]:
            if activity["answerId"] == str(completed_flow_answer.id):
                assert activity["isFlowCompleted"] is True
                assert activity["activityFlowOrder"] == 1
            elif activity["answerId"] == str(in_progress_flow_answer.id):
                assert activity["isFlowCompleted"] is False
                assert activity["activityFlowOrder"] == 1

        # Standalone activity should always be returned
        assert len(applet_data["activities"]) == 1
        activity = applet_data["activities"][0]
        assert activity["answerId"] == str(standalone_answer.id)
        assert activity["isFlowCompleted"] is None
        assert activity["activityFlowOrder"] is None

    @pytest.mark.asyncio
    async def test_multiple_applets_with_different_versions(
        self,
        client: TestClient,
        session: AsyncSession,
        olive: User,
        olive_assigned_two_applets_different_versions: list[AppletFull],
    ) -> None:
        """
        Ensure Olive can query multiple applets with different versions.
        """
        client.login(olive)
        start_date = "2000-01-01"

        # Fetch all applets for Olive (filter_by_version=True)
        response_all_applets = await client.get(
            self.applets_answers_completions_url,
            query={"fromDate": start_date, "filter_by_version": True},
        )
        assert response_all_applets.status_code == http.HTTPStatus.OK
        applets_data = response_all_applets.json().get("result", [])
        assert len(applets_data) >= 2, "Olive must be assigned to at least two applets"

        applet_one = applets_data[0]
        applet_two = applets_data[1]

        # If versions are the same, update one of them
        if applet_one["version"] == applet_two["version"]:
            applet_to_update = await session.get(AppletSchema, uuid.UUID(applet_two["id"]))
            applet_to_update.version = f"{applet_to_update.version}-test"
            session.add(applet_to_update)
            await session.commit()
            await session.refresh(applet_to_update)

            # Re-fetch completions to get updated version numbers
            response_updated_applets = await client.get(
                self.applets_answers_completions_url,
                query={"fromDate": start_date, "filter_by_version": True},
            )
            assert response_updated_applets.status_code == http.HTTPStatus.OK
            updated_applets_data = response_updated_applets.json().get("result", [])
            applet_versions = {
                a["id"]: a["version"] for a in updated_applets_data if a["id"] in {applet_one["id"], applet_two["id"]}
            }
            assert applet_versions[applet_one["id"]] != applet_versions[applet_two["id"]]
            applet_one["version"] = applet_versions[applet_one["id"]]
            applet_two["version"] = applet_versions[applet_two["id"]]
        else:
            assert applet_one["version"] != applet_two["version"]

        # Check each per‑applet response
        for applet in [applet_one, applet_two]:
            response_single_applet = await client.get(
                self.applet_answers_completions_url.format(applet_id=applet["id"]),
                query={"fromDate": start_date, "version": applet["version"]},
            )
            assert response_single_applet.status_code == http.HTTPStatus.OK
            single_applet_data = response_single_applet.json()["result"]
            assert isinstance(single_applet_data, dict)
            assert "activities" in single_applet_data and "activityFlows" in single_applet_data
            assert single_applet_data["id"] == applet["id"]
            assert single_applet_data["version"] == applet["version"]
