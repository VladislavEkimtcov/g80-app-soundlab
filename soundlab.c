/* soundlab.c: Sound Lab, the screen and the line to the phone. What is measured, played, set and put back is in soundlabd.py, the app's service.
 *
 * This process owns the Bluetooth link (g80-platform spec 30 section 13: only the app on the screen may have it): it finds the paired phone where
 * Sound Lab is open and passes lines between that phone and the service. BACK while something is measured: stop, everything is put back. */
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "g80_safety.h"
#include "g80app.h"

#define W G80_APP_W
#define H G80_APP_H
#define TICK 50
#define COL_BAD 0xff5a4fffu

enum { L_OFF, L_ON, L_LIST, L_SERIAL, L_CONNECT, L_HELLO, L_UP, L_PAUSE };      /* the line to the phone */

typedef struct { int fd; char *in, *out; size_t nin, nout; } line;
#define INMAX 65536
#define OUTMAX (2u << 20)

static struct {
    g80_app *a;
    g80_safety safety;
    int parked, sel, pressed, menu, about;
    g80_side side;
    line svc, ph;
    char path[100];
    unsigned svc_try;
    int link, i; uint64_t at;
    struct { char addr[16], name[64]; } dev[8]; int ndev;
    char fail[120];                         /* why there is no phone, for a person */
    /* what the service shows */
    char state[16], text[100], sub[100], own[200], pos[12]; int n, of, vol, bad; double total; uint64_t until;
} G;

static uint64_t now(void) { return g80_now_ms(G.a); }
static int running(void) { return strcmp(G.state, "idle") != 0; }

/* ---------------------------------------------------------------- lines on sockets that never block */
static void hang_up(line *l) { if (l->fd >= 0) close(l->fd); l->fd = -1; l->nin = l->nout = 0; }

static int flush_line(line *l)
{
    while (l->nout) {
        ssize_t k = send(l->fd, l->out, l->nout > 4096 ? 4096 : l->nout, 0);
        if (k < 0) return errno == EAGAIN || errno == EINTR ? 0 : -1;
        memmove(l->out, l->out + k, l->nout -= (size_t)k);
    }
    return 0;
}

static void put(line *l, const char *s, size_t n)
{
    if (l->fd < 0 || l->nout + n + 1 > OUTMAX) return;
    char *o = realloc(l->out, l->nout + n + 1);
    if (!o) return;
    l->out = o;
    memcpy(o + l->nout, s, n);
    o[l->nout + n] = '\n';
    l->nout += n + 1;
}
static void say(line *l, const char *s) { put(l, s, strlen(s)); }

/* Every whole line to f. -1 = the other side is gone. */
static int pull(line *l, void (*f)(char *, size_t))
{
    for (int k = 0; k < 16 && l->fd >= 0; k++) {
        ssize_t r = recv(l->fd, l->in + l->nin, INMAX - l->nin - 1, 0);
        if (r < 0) return errno == EAGAIN || errno == EINTR ? 0 : -1;
        if (r == 0) return -1;
        l->nin += (size_t)r;
        char *s = l->in, *e = l->in + l->nin, *nl;
        while ((nl = memchr(s, '\n', (size_t)(e - s)))) { *nl = 0; f(s, (size_t)(nl - s)); if (l->fd < 0) return 0; s = nl + 1; }
        l->nin = (size_t)(e - s);
        memmove(l->in, s, l->nin);
        if (l->nin >= INMAX - 1) l->nin = 0;
    }
    return 0;
}

/* ---------------------------------------------------------------- the service */
static void copy(char *to, size_t n, const g80j *j, const char *k) { snprintf(to, n, "%s", g80j_gets(j, k, "")); }

static void from_service(char *s, size_t n)
{
    if (n > 2 && s[0] == 'P') { if (G.link == L_UP) put(&G.ph, s + 2, n - 2); return; }
    if (n < 3 || s[0] != 'S') return;
    g80j *j = g80j_parse(s + 2, n - 2, NULL, 0);
    if (!j) return;
    int was = running();
    copy(G.state, sizeof G.state, j, "state"); copy(G.text, sizeof G.text, j, "text"); copy(G.sub, sizeof G.sub, j, "sub");
    copy(G.own, sizeof G.own, j, "own"); copy(G.pos, sizeof G.pos, j, "pos");
    G.n = (int)g80j_getn(j, "n", 0); G.of = (int)g80j_getn(j, "of", 0); G.vol = (int)g80j_getn(j, "vol", -1); G.bad = (int)g80j_getn(j, "bad", 0);
    G.total = g80j_getn(j, "total", 0);
    double left = g80j_getn(j, "left", 0);
    G.until = left > 0 ? now() + (uint64_t)(left * 1000) : 0;
    g80j_free(j);
    if (was != running()) { G.sel = G.menu = G.about = 0; g80_set_title(G.a, running() ? "Measuring" : "Sound Lab"); }
    g80_redraw(G.a);
}

static void service_up(void)
{
    struct sockaddr_un u;
    memset(&u, 0, sizeof u);
    u.sun_family = AF_UNIX;
    snprintf(u.sun_path, sizeof u.sun_path, "%s", G.path);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return;
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    if (connect(fd, (struct sockaddr *)&u, sizeof u)) { close(fd); return; }
    fcntl(fd, F_SETFL, O_NONBLOCK);
    G.svc.fd = fd;
    say(&G.svc, "hi");
    if (G.link == L_UP) say(&G.svc, "phone up phone");
}

/* ---------------------------------------------------------------- the phone */
static void step(int link, unsigned ms) { G.link = link; G.at = now() + ms; g80_redraw(G.a); }

static void no_phone(const char *why)               /* look again in 3 s, as long as the person is on this screen */
{
    snprintf(G.fail, sizeof G.fail, "%s", why);
    step(L_PAUSE, 3000);
}

static void next_phone(void)
{
    char c[40];
    if (++G.i >= G.ndev) {
        no_phone(G.ndev ? "Open Sound Lab on the phone" : "Pair the phone with the car first (Setup > Bluetooth)");
        return;
    }
    snprintf(c, sizeof c, "serial %s", G.dev[G.i].addr);
    step(L_SERIAL, 30000);
    g80_bt(G.a, c);
}

static void phone_off(const char *why)              /* the person's wish, or it is over; why: shown, "" = nothing to say */
{
    if (G.link == L_UP) say(&G.svc, "phone down");
    hang_up(&G.ph);
    if (G.link != L_OFF) g80_bt(G.a, "off");
    snprintf(G.fail, sizeof G.fail, "%s", why);
    step(L_OFF, 0);
}

static void phone_on(void)
{
    if (G.link != L_OFF) return;
    if (!g80_bt_there(G.a)) { snprintf(G.fail, sizeof G.fail, "This needs a newer version of Apps on the car (1.17.0)"); g80_redraw(G.a); return; }
    G.fail[0] = 0;
    step(L_ON, 25000);
    g80_bt(G.a, "on");
}

static void from_phone(char *s, size_t n)
{
    if (G.link == L_HELLO) {                        /* the first line shows that it is our app */
        char t[90];
        snprintf(t, sizeof t, "phone up %s", G.dev[G.i].name);
        say(&G.svc, t);
        G.fail[0] = 0;
        step(L_UP, 0);
    }
    if (g80_safety_is_blocking(&G.safety)) {        /* not in P, and nobody said "passenger": no sounds, no settings */
        g80j *j = g80j_parse(s, n, NULL, 0);
        const char *t = j ? g80j_gets(j, "t", "") : "";
        int no = !strcmp(t, "take") || !strcmp(t, "level");
        g80j_free(j);
        if (no) { say(&G.ph, "{\"t\": \"over\", \"why\": \"parked\", \"text\": \"Shift to P first.\"}"); return; }
    }
    if (G.svc.fd >= 0 && G.svc.nout + n + 3 < OUTMAX) {
        char *o = realloc(G.svc.out, G.svc.nout + n + 3);
        if (!o) return;
        G.svc.out = o;
        o += G.svc.nout;
        o[0] = 'P'; o[1] = ' '; memcpy(o + 2, s, n); o[n + 2] = '\n';
        G.svc.nout += n + 3;
    }
}

static void phone_lost(void)
{
    if (G.link == L_UP) say(&G.svc, "phone down");
    hang_up(&G.ph);
    no_phone("The link to the phone is gone. Looking for it again");
}

static void on_bt(g80_app *a, const char *l, void *ud)
{
    char r[200];
    (void)ud;
    if (!strncmp(l, "log ", 4)) { g80_log("bt %s", l + 4); return; }
    if (!strncmp(l, "gone ", 5) || !strncmp(l, "no ", 3)) {
        const char *w = strchr(l, ' ') + 1;
        if (G.link == L_OFF) return;
        if (G.link == L_UP) say(&G.svc, "phone down");
        hang_up(&G.ph);
        snprintf(G.fail, sizeof G.fail, "%s", !strcmp(w, "call") ? "A call is on. Connect again after it" : !strcmp(w, "phone") ? "The car's Bluetooth is not ready yet. Try again in a minute" :
                 !strcmp(w, "idle") || !strcmp(w, "screen") || !strcmp(w, "off") ? "" : "The car's Bluetooth cannot be used now");
        step(L_OFF, 0);
        return;
    }
    if (!strcmp(l, "ready") && G.link == L_ON) { G.ndev = 0; step(L_LIST, 15000); g80_bt(a, "paired"); return; }
    if (!strncmp(l, "device ", 7) && G.link == L_LIST) {
        unsigned cod = 0; int n = 0; char addr[16];
        if (sscanf(l + 7, "%12s %x %n", addr, &cod, &n) >= 2 && G.ndev < 8 && ((cod >> 8 & 31) == 2 || !cod)) {    /* a phone, or a class nobody told */
            snprintf(G.dev[G.ndev].addr, 16, "%s", addr);
            snprintf(G.dev[G.ndev++].name, 64, "%s", n && l[7 + n] ? l + 7 + n : "Phone");
        }
        return;
    }
    if (!strcmp(l, "lost")) { if (G.link == L_UP || G.link == L_HELLO) phone_lost(); return; }
    if (strncmp(l, "done ", 5)) return;
    l += 5;
    if (!strncmp(l, "paired ", 7) && G.link == L_LIST) { G.i = -1; next_phone(); }
    else if (!strncmp(l, "serial ", 7) && G.link == L_SERIAL) {
        if (strcmp(l + 7, "ok")) { next_phone(); return; }
        snprintf(r, sizeof r, "connect %s", G.dev[G.i].addr);
        step(L_CONNECT, 60000);
        g80_bt(a, r);
    } else if (!strncmp(l, "connect ", 8) && G.link == L_CONNECT) {
        if (strncmp(l + 8, "ok ", 3)) { next_phone(); return; }
        G.ph.fd = g80_bt_open(l + 11);
        if (G.ph.fd < 0) { next_phone(); return; }
        step(L_HELLO, 10000);
        say(&G.ph, "{\"t\": \"who\"}");
    }
}

static void tick(g80_app *a, void *ud)
{
    static unsigned n;
    (void)ud;
    if (g80_headless(a)) { struct timespec t = { 0, 20 * 1000000L }; nanosleep(&t, NULL); }       /* tests: the clock is virtual, the service is real */
    if (G.svc.fd < 0 && n % 20 == 0) service_up();
    if (G.svc.fd >= 0 && (pull(&G.svc, from_service) || flush_line(&G.svc))) {
        hang_up(&G.svc);
        if (running()) { strcpy(G.state, "idle"); snprintf(G.text, sizeof G.text, "Sound Lab has stopped inside. It puts your settings back"); G.bad = 1; }
        g80_redraw(a);
    }
    if (G.ph.fd >= 0 && (pull(&G.ph, from_phone) || flush_line(&G.ph))) phone_lost();
    if (G.link != L_OFF && G.link != L_UP && now() >= G.at) {
        if (G.link == L_PAUSE) { G.ndev = 0; step(L_LIST, 15000); g80_bt(a, "paired"); }
        else if (G.link == L_HELLO) { hang_up(&G.ph); g80_bt(a, "disconnect"); next_phone(); }
        else phone_off("The car's Bluetooth does not answer");
    }
    if (++n % 5 == 0 && (G.until || (G.link != L_OFF && G.link != L_UP))) g80_redraw(a);
}

/* ---------------------------------------------------------------- the screen */
enum { A_PHONE, A_QUICK, A_ALL, A_N };
enum { M_PHONE, M_QUICK, M_ALL, M_ABOUT, M_N };         /* the side menu: the same, and what the app does */

static const char *phone_label(void) { return G.link == L_OFF ? "Connect the phone" : "Disconnect"; }

static void act_box(int i, double *x, double *y, double *w, double *h) { *x = 40 + i * 408; *y = 420; *w = 384; *h = 110; }

static void dots(cairo_t *cr, double x, double y)
{
    unsigned k = (unsigned)(now() / 300) % 3;
    for (unsigned i = 0; i < 3; i++) { g80_set_color(cr, i == k ? G80_COL_FOCUS : 0x3fa9f544u); cairo_arc(cr, x + i * 30, y, 9, 0, 6.2832); cairo_fill(cr); }
}

static void fit(cairo_t *cr, g80_font f, double px, double x, double y, double w, uint32_t c, const char *t)
{
    while (px > 24 && g80_text_width(cr, f, px, t) > w) px -= 1;
    g80_text(cr, f, px, x, y, c, t);
}

static void draw_home(cairo_t *cr)
{
    static const char *const S[] = { "", "Getting the car's Bluetooth", "Looking for your phone", "Looking for your phone", "Connecting", "Connecting", "", "" };
    char t[200];
    g80_text(cr, G80_FONT_BOLD, 52, 40, 74, G80_COL_TEXT, "Sound Lab");
    if (G.link == L_UP) {
        snprintf(t, sizeof t, "%.40s is connected", G.dev[G.i].name);
        fit(cr, G80_FONT_BOLD, 48, 40, 190, W - 80, G80_COL_OK, t);
        g80_text(cr, G80_FONT_REGULAR, 36, 40, 246, G80_COL_TEXT, "Go on with the phone. It tells you every step.");
    } else {
        g80_text(cr, G80_FONT_BOLD, 40, 40, 170, G80_COL_TEXT, "1.  Turn on the radio, windows closed, fan off");
        g80_text(cr, G80_FONT_BOLD, 40, 40, 230, G80_COL_TEXT, "2.  Open Sound Lab on your phone");
        const char *s = G.link == L_PAUSE || G.link == L_OFF ? G.fail : S[G.link];
        if (*s) fit(cr, G80_FONT_REGULAR, 34, 40 + (G.link != L_OFF ? 120 : 0), 292, W - 200, G.link == L_OFF ? G80_COL_WARN : G80_COL_TEXT2, s);
        if (G.link != L_OFF) dots(cr, 52, 280);
    }
    if (*G.text) fit(cr, G80_FONT_BOLD, 34, 40, 350, W - 80, G.bad ? COL_BAD : G80_COL_OK, G.text);
    if (*G.sub) fit(cr, G80_FONT_REGULAR, 30, 40, 392, W - 80, G80_COL_TEXT2, G.sub);
    const char *lab[A_N] = { phone_label(), "Short, no Bluetooth", "Long, no Bluetooth" };
    for (int i = 0; i < A_N; i++) {
        g80_button b = { 0, 0, 0, 0, lab[i], G.sel == i, G.pressed == i + 1, 0, 0 };
        act_box(i, &b.x, &b.y, &b.w, &b.h);
        g80_button_draw(cr, &b, 34);
    }
    g80_text(cr, G80_FONT_REGULAR, 28, 40, 584, G80_COL_TEXT2, G.link == L_OFF ? "The phone's calls and music pause while it is connected to Sound Lab." :
             "Calls are paused. Your settings go back when you leave.");
}

static void draw_run(cairo_t *cr)
{
    char t[120];
    double left = G.until > now() ? (double)(G.until - now()) / 1000 : 0;
    int turn = !strcmp(G.state, "turn"), play = !strcmp(G.state, "play");
    if (G.of) { snprintf(t, sizeof t, "Step %d of %d", G.n, G.of); g80_text(cr, G80_FONT_BOLD, 38, 40, 66, G80_COL_TEXT2, t); }
    if (G.vol >= 0) { snprintf(t, sizeof t, "Volume %d", G.vol); g80_text(cr, G80_FONT_BOLD, 38, W - 40 - g80_text_width(cr, G80_FONT_BOLD, 38, t), 66, G80_COL_TEXT2, t); }
    g80_text_box(cr, G80_FONT_BOLD, 64, 40, 40, 90, W - 80, 180, G80_ALIGN_CENTER, turn ? G80_COL_WARN : G80_COL_TEXT, G.text);
    if (*G.sub) g80_text_box(cr, G80_FONT_REGULAR, 40, 30, 40, 270, W - 80, 60, G80_ALIGN_CENTER, G80_COL_TEXT2, G.sub);
    if (G.until) {
        snprintf(t, sizeof t, "%d", (int)(left + 0.99));
        g80_text(cr, G80_FONT_BOLD, 96, (W - g80_text_width(cr, G80_FONT_BOLD, 96, t)) / 2, 430, G80_COL_FOCUS, t);
    } else dots(cr, W / 2 - 30, 400);
    if (play && G.total > 0) {
        double k = 1 - left / G.total;
        g80_set_color(cr, G80_COL_PANEL); g80_round_rect(cr, 40, 462, W - 80, 14, 7); cairo_fill(cr);
        g80_set_color(cr, G80_COL_FOCUS); g80_round_rect(cr, 40, 462, 14 + (W - 94) * (k < 0 ? 0 : k > 1 ? 1 : k), 14, 7); cairo_fill(cr);
    }
    g80_button b = { W / 2 - 300, 505, 600, 96, "Stop", 1, G.pressed == 9, !strcmp(G.state, "close"), 0 };
    g80_button_draw(cr, &b, 40);
}

static void draw(g80_app *a, cairo_t *cr, void *ud)
{
    (void)a; (void)ud;
    g80_fill_background(cr, W, H);
    if (running()) draw_run(cr);
    else if (G.about) {
        g80_text(cr, G80_FONT_BOLD, 52, 40, 74, G80_COL_TEXT, "About");
        g80_text_box(cr, G80_FONT_REGULAR, 34, 28, 40, 100, W - 80, 480, G80_ALIGN_LEFT, G80_COL_TEXT,
                     "Sound Lab plays test sounds with your sound settings and with others, and a phone records them. It corrects nothing.\n"
                     "Your settings are saved on the card first and put back at the end, also after Stop or a loss of power.\n"
                     "The recordings are on the phone, in Download/SoundLab. The car's notes are on the card, in Documents/soundlab.");
    } else draw_home(cr);
    if (G.menu) {
        g80_side_row r[M_N] = { { phone_label(), NULL, G80_SIDE_PLAIN, 0 }, { "Short, no Bluetooth", NULL, G80_SIDE_PLAIN, 0 },
                                { "Long, no Bluetooth", NULL, G80_SIDE_PLAIN, 0 }, { "About", NULL, G80_SIDE_PLAIN, 0 } };
        g80_side_draw(cr, &G.side, r, 0, H);
    }
    g80_safety_draw(&G.safety, cr);
}

static void act(void)
{
    if (running()) { say(&G.svc, "stop"); return; }
    if (G.sel == A_PHONE) { if (G.link == L_OFF) phone_on(); else phone_off(""); return; }
    if (G.svc.fd < 0) { g80_toast(G.a, "Sound Lab is still starting. Try again in a moment.", 3000); return; }
    if (G.parked != 1) { g80_toast(G.a, "Shift to P first.", 3000); return; }
    if (G.link != L_OFF) phone_off("");             /* it would ring into the measurement */
    say(&G.svc, G.sel == A_QUICK ? "solo quick" : "solo all");
}

static void pick(int row)                           /* a row of the side menu */
{
    G.menu = 0;
    if (row == M_ABOUT) G.about = 1;
    else if (row >= 0) { G.about = 0; G.sel = row; act(); }
    g80_redraw(G.a);
}

static void on_key(g80_app *a, g80_key k, g80_keystate st, int n, void *ud)
{
    (void)ud;
    if (g80_safety_on_key(&G.safety, k, st, n)) return;
    if (st != G80_PRESS) return;
    if (k == G80_KEY_MENU) { if (!running() && !(G.menu = !G.menu)) pick(G80_SIDE_BESIDE); else if (G.menu) g80_side_open(&G.side, M_N); g80_redraw(a); return; }
    if (G.menu && !running()) {
        if (k == G80_KEY_BACK || k == G80_KEY_LEFT) pick(G80_SIDE_BESIDE);
        else if (k == G80_KEY_PUSH) pick(G.side.sel);
        else if (k == G80_KEY_JOG || k == G80_KEY_UP || k == G80_KEY_DOWN) g80_side_move(&G.side, H, k == G80_KEY_JOG ? n : k == G80_KEY_UP ? -1 : 1);
        g80_redraw(a);
        return;
    }
    if (G.about && !running() && (k == G80_KEY_BACK || k == G80_KEY_PUSH)) { G.about = 0; g80_redraw(a); return; }
    if (k == G80_KEY_BACK) { if (running()) say(&G.svc, "stop"); else g80_back_unhandled(a); return; }
    if (k == G80_KEY_PUSH) act();
    else if (!running()) {
        if (k == G80_KEY_LEFT) n = -1; else if (k == G80_KEY_RIGHT) n = 1; else if (k != G80_KEY_JOG) return;
        G.sel = G.sel + n < 0 ? 0 : G.sel + n >= A_N ? A_N - 1 : G.sel + n;
    }
    g80_redraw(a);
}

static int hit(int x, int y)            /* 0 nothing, 9 Stop, else button + 1 */
{
    if (running()) return x >= W / 2 - 300 && x < W / 2 + 300 && y >= 490 ? 9 : 0;
    for (int i = 0; i < A_N; i++) { double bx, by, w, h; act_box(i, &bx, &by, &w, &h); if (x >= bx && x < bx + w && y >= by && y < by + h) return i + 1; }
    return 0;
}

static void on_pointer(g80_app *a, g80_ptr kind, int x, int y, void *ud)
{
    (void)ud;
    if (g80_safety_on_pointer(&G.safety, kind, x, y)) return;
    if (G.menu) { if (g80_side_drag(&G.side, 0, H, kind, x, y)) g80_redraw(a); return; }
    int p = kind == G80_PTR_UP || G.about ? 0 : hit(x, y);
    if (p != G.pressed) { G.pressed = p; g80_redraw(a); }
}

static void on_tap(g80_app *a, int x, int y, void *ud)
{
    (void)ud;
    if (g80_safety_on_tap(&G.safety, x, y)) return;
    if (G.menu) { if (!G.side.dragged) { int r = g80_side_hit(&G.side, 0, H, x, y); if (r != G80_SIDE_EMPTY) pick(r); } return; }
    if (G.about && !running()) { G.about = 0; g80_redraw(a); return; }
    int p = hit(x, y);
    if (!p) return;
    if (p != 9) G.sel = p - 1;
    act();
    g80_redraw(a);
}

static void on_bg(g80_app *a, void *ud)             /* the launcher takes the Bluetooth back now, and nobody sees "Stop" any more */
{
    (void)a; (void)ud;
    if (running()) say(&G.svc, "stop");
    if (G.svc.fd >= 0) flush_line(&G.svc);
}

static void on_parked(g80_app *a, int parked, void *ud)
{
    (void)ud;
    if (parked != 1 && G.parked == 1 && running()) { say(&G.svc, "stop"); g80_toast(a, "Not in P: stopped.", 4000); }
    G.parked = parked;
    g80_safety_on_parked(&G.safety, parked);
    g80_redraw(a);
}

static void on_quit(g80_app *a, void *ud) { (void)a; (void)ud; hang_up(&G.ph); hang_up(&G.svc); }

int main(int argc, char **argv)
{
    G.svc.fd = G.ph.fd = -1;
    G.svc.in = malloc(INMAX); G.ph.in = malloc(INMAX);
    G.a = g80_init(&argc, argv, "soundlab");
    if (!G.a || !G.svc.in || !G.ph.in) return 1;
    const char *p = getenv("G80_SOUNDLAB_SOCK");
    snprintf(G.path, sizeof G.path, "%s", p && *p ? p : "/tmp/g80soundlab.sock");
    strcpy(G.state, "idle");
    G.vol = -1;
    G.parked = g80_is_parked(G.a);
    g80_safety_style st = g80_safety_style_dark();
    g80_safety_init(&G.safety, G.a, "soundlab", &st);
    g80_timer_add(G.a, TICK, TICK, 0, tick, NULL);
    g80_callbacks cb;
    memset(&cb, 0, sizeof cb);
    cb.on_draw = draw; cb.on_key = on_key; cb.on_pointer = on_pointer; cb.on_tap = on_tap;
    cb.on_bg = on_bg; cb.on_quit = on_quit; cb.on_parked = on_parked; cb.on_bt = on_bt;
    phone_on();
    return g80_run(G.a, &cb, NULL);
}
