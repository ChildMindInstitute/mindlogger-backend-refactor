from fastapi import Body, Depends

from apps.logs.crud.notification import NotificationLogCRUD
from apps.logs.domain import NotificationLogCreate, PublicNotificationLog
from apps.shared.domain import Response
from apps.users.services.user import UserService
from infrastructure.database import atomic
from infrastructure.database.deps import get_session


async def notification_log_create(
    schema: NotificationLogCreate = Body(...),
    session=Depends(get_session),
) -> Response[PublicNotificationLog]:
    """Creates a new NotificationLog."""
    async with atomic(session):
        # TODO: when mobile is ready for authentication, we will have to get
        # user info from get_current_user dependency. For now keep user_id
        # as email
        email = schema.user_id
        user = await UserService(session).get_by_email(email)
        notification_log = await NotificationLogCRUD(session).save(schema=schema, user_id=str(user.id))

    return Response(result=notification_log)
