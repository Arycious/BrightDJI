/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * n3_logo_redirect.h — Zero-/system-write BRIGHT Start-/Idle-Logo & Custom Disconnect Wallpaper
 * interposer for DJI Goggles N3 (`e3t_zv300`, fw `01.00.0900`).
 *
 * Verified directly on live N3 hardware (`libimageloader.so` + `/system/etc/extern_bitmap/`):
 *   - `libimageloader.so` loads `/system/etc/extern_bitmap/<name>.jpg` via `fopen()`, `access()`, and `stat()`
 *     (Bionic `fopen`/`access` call internal `__openat`/`__faccessat` directly without going through PLT
 *     `open`/`openat`), so all 7 entry points (`fopen`, `fopen64`, `access`, `faccessat`, `open`, `openat`,
 *     `stat`, `fstatat`) are interposed cleanly here.
 *   - Active strictly inside `dji_glasses` (`dji_tap_role != 2`), instant opt-out via `PATH_NO_MENU`,
 *     and zero recursion via direct `SYS_faccessat` / `SYS_openat` / `SYS_newfstatat` syscalls.
 *
 * Slots:
 *   1) Disconnect / Home background (`background_disconnect_bright.jpg`, 1920x1080) -> `PATH_CUSTOM_BG`
 *      (`/data/dji/bright_custom_bg.jpg`, falls back to `PATH_BRIGHT_LOGO`, else stock)
 *   2) Screensaver / Idle slideshow (`screenprotector_1..3.jpg`, 2304x1080) -> `PATH_BRIGHT_IDLE`
 *      (`/data/dji/bright_idle_logo.jpg`)
 *   3) Guide / Tutorial / Splash (`flight_tutorial_background.jpg`, `img_guide_with_osd.jpg`, 1920x1080)
 *      -> `PATH_BRIGHT_LOGO` (`/data/dji/bright_boot_logo.jpg`)
 */
#ifndef N3_LOGO_REDIRECT_H
#define N3_LOGO_REDIRECT_H

typedef FILE *(*bright_fopen_fn_t)(const char *, const char *);
static bright_fopen_fn_t g_bright_stock_fopen   = NULL;
static bright_fopen_fn_t g_bright_stock_fopen64 = NULL;
static int               g_bright_logged_slots  = 0;

static inline const char *bright_maybe_redirect_logo(const char *path)
{
    if (!path || strncmp(path, "/system/etc/extern_bitmap/", 26) != 0) return path;
    if (__atomic_load_n(&dji_tap_role, __ATOMIC_RELAXED) == 2) return path;
    const char *base = path + 26;
    size_t len = strlen(base);
    if (len < 8 || base[len - 1] != 'g' || base[len - 2] != 'p' || base[len - 3] != 'j' || base[len - 4] != '.')
        return path;

    int slot = 0; /* 1 = custom disconnect bg, 2 = 2304x1080 idle logo, 3 = 1920x1080 start/guide logo */
    if (strcmp(base, "background_disconnect_bright.jpg") == 0 ||
        strcmp(base, "background_disconnect.jpg") == 0 ||
        strcmp(base, "background_home.jpg") == 0) {
        slot = 1;
    } else if (strcmp(base, "screenprotector_1.jpg") == 0 ||
               strcmp(base, "screenprotector_2.jpg") == 0 ||
               strcmp(base, "screenprotector_3.jpg") == 0) {
        slot = 2;
    } else if (strcmp(base, "flight_tutorial_background.jpg") == 0 ||
               strcmp(base, "img_guide_with_osd.jpg") == 0 ||
               strcmp(base, "boot_logo.jpg") == 0 ||
               strcmp(base, "splash.jpg") == 0 ||
               strcmp(base, "startup_logo.jpg") == 0) {
        slot = 3;
    } else {
        return path;
    }

    if (syscall(SYS_faccessat, AT_FDCWD, PATH_NO_MENU, F_OK, 0) == 0)
        return path;

    const char *target = NULL;
    if (slot == 1) {
        if (syscall(SYS_faccessat, AT_FDCWD, PATH_CUSTOM_BG, R_OK, 0) == 0)
            target = PATH_CUSTOM_BG;
        else if (syscall(SYS_faccessat, AT_FDCWD, PATH_BRIGHT_LOGO, R_OK, 0) == 0)
            target = PATH_BRIGHT_LOGO;
    } else if (slot == 2) {
        if (syscall(SYS_faccessat, AT_FDCWD, PATH_BRIGHT_IDLE, R_OK, 0) == 0)
            target = PATH_BRIGHT_IDLE;
    } else if (slot == 3) {
        if (syscall(SYS_faccessat, AT_FDCWD, PATH_BRIGHT_LOGO, R_OK, 0) == 0)
            target = PATH_BRIGHT_LOGO;
    }
    if (!target)
        return path;

    int bit = 1 << slot;
    int prev = __atomic_fetch_or(&g_bright_logged_slots, bit, __ATOMIC_RELAXED);
    if (!(prev & bit)) {
        char lbuf[192];
        int ln = snprintf(lbuf, sizeof lbuf, "Wallpaper redirect [slot %d]: %s -> %s", slot, base, target);
        if (ln > 0) {
            int lfd = (int)syscall(SYS_openat, AT_FDCWD, PATH_MENU_LOG, O_WRONLY | O_CREAT | O_APPEND, 0666);
            if (lfd >= 0) {
                (void)write(lfd, lbuf, (size_t)(ln < (int)sizeof(lbuf) ? ln : (int)sizeof(lbuf) - 1));
                (void)write(lfd, "\n", 1);
                close(lfd);
            }
        }
    }
    return target;
}

__attribute__((visibility("default")))
FILE *fopen(const char *path, const char *mode)
{
    bright_fopen_fn_t next = __atomic_load_n(&g_bright_stock_fopen, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (bright_fopen_fn_t)dlsym(RTLD_NEXT, "fopen");
        if (next) __atomic_store_n(&g_bright_stock_fopen, next, __ATOMIC_RELEASE);
    }
    if (!next) return NULL;
    return next(bright_maybe_redirect_logo(path), mode);
}

#ifndef fopen64
__attribute__((visibility("default")))
FILE *fopen64(const char *path, const char *mode)
{
    bright_fopen_fn_t next = __atomic_load_n(&g_bright_stock_fopen64, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (bright_fopen_fn_t)dlsym(RTLD_NEXT, "fopen64");
        if (!next) next = (bright_fopen_fn_t)dlsym(RTLD_NEXT, "fopen");
        if (next) __atomic_store_n(&g_bright_stock_fopen64, next, __ATOMIC_RELEASE);
    }
    if (!next) return NULL;
    return next(bright_maybe_redirect_logo(path), mode);
}
#endif

__attribute__((visibility("default")))
int access(const char *path, int amode)
{
    return (int)syscall(SYS_faccessat, AT_FDCWD, bright_maybe_redirect_logo(path), amode, 0);
}

__attribute__((visibility("default")))
int faccessat(int dirfd, const char *path, int amode, int flags)
{
    return (int)syscall(SYS_faccessat, dirfd, bright_maybe_redirect_logo(path), amode, flags);
}

__attribute__((visibility("default")))
int openat(int dirfd, const char *path, int flags, ...)
{
    mode_t mode = 0;
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, unsigned int);
        va_end(ap);
    }
    return (int)syscall(SYS_openat, dirfd, bright_maybe_redirect_logo(path), flags, mode);
}

__attribute__((visibility("default")))
int open(const char *path, int flags, ...)
{
    mode_t mode = 0;
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list ap;
        va_start(ap, flags);
        mode = (mode_t)va_arg(ap, unsigned int);
        va_end(ap);
    }
    return (int)syscall(SYS_openat, AT_FDCWD, bright_maybe_redirect_logo(path), flags, mode);
}

#ifdef SYS_newfstatat
__attribute__((visibility("default")))
int fstatat(int dirfd, const char *path, struct stat *buf, int flags)
{
    return (int)syscall(SYS_newfstatat, dirfd, bright_maybe_redirect_logo(path), buf, flags);
}

__attribute__((visibility("default")))
int stat(const char *path, struct stat *buf)
{
    return (int)syscall(SYS_newfstatat, AT_FDCWD, bright_maybe_redirect_logo(path), buf, 0);
}
#endif

#endif /* N3_LOGO_REDIRECT_H */
