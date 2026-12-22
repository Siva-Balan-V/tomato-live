from app.database.session import Base

# Import model modules here so Alembic can discover metadata when models are added.
# from app.modules.users import models as users_models  # noqa: F401

metadata = Base.metadata
