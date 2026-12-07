if __name__ == "__main__":
    from app.services.update_boot_guard import guard_boot

    # Before the app is imported: code from an update that keeps crashing here is replaced by the previous commit.
    guard_boot()

    from app.main import main

    main()
