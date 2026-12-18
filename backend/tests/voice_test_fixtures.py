"""Real tenant memberships for voice service and API tests."""
from dbfixtures import TEST_ORGANIZATION
from forge_backend.models import Organization, OrganizationMembership, Role


async def seed_voice_people(session, users):
    session.add(Organization(id=TEST_ORGANIZATION, name="Voice test", slug="voice-test"))
    original_roles = {user.id: user.role for user in users}
    for user in users:
        if user.role == "admin":
            user.role = "rep"
    session.add_all(users)
    await session.flush()
    for user in users:
        original_role = original_roles[user.id]
        role = Role(id=f"test-role-{original_role}", organization_id=TEST_ORGANIZATION,
                    name=original_role, system_name=user.role)
        session.add(role)
        await session.flush()
        session.add(OrganizationMembership(organization_id=TEST_ORGANIZATION,
                                           user_id=user.id, role_id=role.id))
    await session.flush()
