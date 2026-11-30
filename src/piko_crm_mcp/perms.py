"""Roles and what they allow. Pure: no database, no clock.

A member holds exactly one role. A role is a set of module flags (`<action>:<module>`) plus
capabilities. The `apps` capability decides whether the member may write through a connected
agent at all: a connection's effective access is the *smaller* of its grant and the role.
"""

MODULES = ('contact', 'organization', 'deal', 'task', 'note')
ACTIONS = ('view', 'create', 'edit', 'delete')
CAPS = ('apps', 'members', 'settings')
ROLES = ('owner', 'admin', 'sales', 'viewer')


def _flags(actions, modules=MODULES):
    return frozenset(f'{action}:{module}' for action in actions for module in modules)


PRESETS = {
    'owner': _flags(ACTIONS) | {'apps', 'members', 'settings'},
    'admin': _flags(ACTIONS) | {'apps', 'members', 'settings'},
    'sales': _flags(('view', 'create', 'edit')) | {'apps'},
    'viewer': _flags(('view',)),
}


def perms_of(role):
    if role not in PRESETS:
        raise ValueError(role)
    return PRESETS[role]


def allows(perms, need):
    return need in perms


def effective_access(perms, granted):
    """The access one connection really has: `write` only when granted *and* the role may write through apps."""
    return 'write' if granted == 'write' and allows(perms, 'apps') else 'read'
