from .extensions import login_manager
from .database import get_user_by_netid


@login_manager.user_loader
def load_user(net_id):
    return get_user_by_netid([net_id])
