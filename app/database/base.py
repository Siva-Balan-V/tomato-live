from app.database.session import Base

# Import model modules here so Alembic can discover metadata when models are added.
from app.modules.dispatch import models as dispatch_models  # noqa: F401
from app.modules.orders import models as orders_models  # noqa: F401
from app.modules.payments import models as payments_models  # noqa: F401
from app.modules.restaurants import models as restaurants_models  # noqa: F401
from app.modules.riders import models as riders_models  # noqa: F401
from app.modules.users import models as users_models  # noqa: F401

metadata = Base.metadata
