if __name__ == "__main__":
    from app.services.update_boot_guard import guard_boot

    # Before the app is imported: code from an update that keeps crashing here is replaced by the previous commit.
    guard_boot()

    from app.aiogram_loading import load_aiogram
    from app.config import get_settings

    # Before any module that imports aiogram.
    load_aiogram(on_demand=not get_settings().telegram_schemas_at_start)

    from app.main import main

    main()
