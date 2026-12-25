// zjchip: chip-music decoder helper for ZeroJ (a separate GPL program, see src/zjchip/README.md).
//   zjchip info <file|-> [--type vgm|sid]   one JSON line: {"duration": s, "title": "", "artist": ""}
//   zjchip pcm  <file|-> [--type vgm|sid]   raw s16le stereo 44100 Hz on stdout until the end
// VGM/VGZ/S98/DRO/GYM through libvgm (looped tracks: 2 loops + 8 s fade), SID through libsidplayfp
// with the SIDLite engine (length from HVSC Songlengths.md5 found above the file, else 180 s, 2 s fade).
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

#include "player/playerbase.hpp"
#include "player/vgmplayer.hpp"
#include "player/s98player.hpp"
#include "player/droplayer.hpp"
#include "player/gymplayer.hpp"
#include "player/playera.hpp"
#include "utils/DataLoader.h"
#include "utils/MemoryLoader.h"

#include "sidplayfp/sidplayfp.h"
#include "sidplayfp/SidTune.h"
#include "sidplayfp/SidTuneInfo.h"
#include "sidplayfp/SidConfig.h"
#include "sidplayfp/SidInfo.h"
#include "utils/SidDatabase.h"
#include "builders/sidlite-builder/sidlite.h"

static const unsigned RATE = 44100;
static const double SID_DEFAULT = 180.0, SID_FADE = 2.0, VGM_FADE = 8.0;

static bool read_all(const char *path, std::vector<unsigned char> &out) {
    FILE *f = strcmp(path, "-") ? fopen(path, "rb") : stdin;
    if (!f) return false;
#ifdef _WIN32
    if (f == stdin) _setmode(_fileno(stdin), _O_BINARY);
#endif
    unsigned char buf[65536];
    size_t n;
    while ((n = fread(buf, 1, sizeof buf, f)) > 0) {
        out.insert(out.end(), buf, buf + n);
        if (out.size() > (64u << 20)) break;              // no chip tune is this big
    }
    if (f != stdin) fclose(f);
    return !out.empty();
}

static std::string json_str(const std::string &s) {
    std::string o = "\"";
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') { o += '\\'; o += (char)c; }
        else if (c < 0x20) { char b[8]; snprintf(b, sizeof b, "\\u%04x", c); o += b; }
        else o += (char)c;
    }
    return o + "\"";
}

static std::string latin1_to_utf8(const char *s) {   // SID headers are Latin-1
    std::string o;
    for (; s && *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (c < 0x80) o += (char)c;
        else { o += (char)(0xC0 | (c >> 6)); o += (char)(0x80 | (c & 0x3F)); }
    }
    return o;
}

static void put_info(double dur, const std::string &title, const std::string &artist, bool pcm = false) {
    // pcm mode: the same line on stderr, prefixed (a NAS stream has no file left to ask)
    fprintf(pcm ? stderr : stdout, "%s{\"duration\": %.3f, \"title\": %s, \"artist\": %s}\n",
            pcm ? "ZJINFO " : "", dur, json_str(title).c_str(), json_str(artist).c_str());
    fflush(pcm ? stderr : stdout);
}

static int write_out(const short *s, size_t frames) {   // 0 when stdout is gone (reader stopped)
    return fwrite(s, 4, frames, stdout) == frames;
}

// ---------------------------------------------------------------- VGM

static int do_vgm(std::vector<unsigned char> &data, bool pcm) {
    PlayerA player;
    player.RegisterPlayerEngine(new VGMPlayer);
    player.RegisterPlayerEngine(new S98Player);
    player.RegisterPlayerEngine(new DROPlayer);
    player.RegisterPlayerEngine(new GYMPlayer);
    if (player.SetOutputSettings(RATE, 2, 16, 2048)) return 3;
    PlayerA::Config c = player.GetConfiguration();
    c.masterVol = 0x10000;
    c.loopCount = 2;
    c.fadeSmpls = (UINT32)(RATE * VGM_FADE);
    c.endSilenceSmpls = 0;
    c.pbSpeed = 1.0;
    player.SetConfiguration(c);
    // MemoryLoader keeps the pointer; gzip (VGZ) is unpacked by the loader itself
    DATA_LOADER *dl = MemoryLoader_Init(data.data(), (UINT32)data.size());
    if (!dl) return 3;
    DataLoader_SetPreloadBytes(dl, 0x100);
    if (DataLoader_Load(dl)) { DataLoader_Deinit(dl); return 4; }
    if (player.LoadFile(dl)) { DataLoader_Deinit(dl); return 4; }
    PlayerBase *e = player.GetPlayer();
    UINT32 loops = c.loopCount;
    if (e->GetPlayerType() == FCC_VGM) {                   // a VGM can ask for more/fewer loops
        loops = dynamic_cast<VGMPlayer *>(e)->GetModifiedLoopCount(loops);
        player.SetLoopCount(loops);
    }
    player.Start();                                        // timing needs Start (sample rate ratios)
    UINT32 total = e->Tick2Sample(e->GetTotalPlayTicks(loops));
    if (e->GetLoopTicks() > 0) total += player.GetFadeSamples();
    double dur = (double)total / RATE;
    {
        std::string title, artist, game;
        const char *const *tags = e->GetTags();
        for (; tags && tags[0]; tags += 2) {
            if (!strcmp(tags[0], "TITLE")) title = tags[1];
            else if (!strcmp(tags[0], "ARTIST")) artist = tags[1];
            else if (!strcmp(tags[0], "GAME")) game = tags[1];
        }
        if (!game.empty()) title = title.empty() ? game : title + " (" + game + ")";
        put_info(dur, title, artist, pcm);
    }
    if (!pcm) {
        player.Stop();
        player.UnloadFile();
        DataLoader_Deinit(dl);
        return 0;
    }
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    std::vector<short> buf(2048 * 2);
    while (total) {
        UINT32 n = total > 2048 ? 2048 : total;
        memset(buf.data(), 0, n * 4);
        player.Render(n * 4, buf.data());                  // 16-bit stereo, machine order (LE on both targets)
        if (!write_out(buf.data(), n)) break;
        total -= n;
    }
    player.Stop();
    player.UnloadFile();
    DataLoader_Deinit(dl);
    fflush(stdout);
    return 0;
}

// ---------------------------------------------------------------- SID

static std::string find_songlengths(const char *path) {
    if (!strcmp(path, "-")) return "";
    std::string d = path;
    for (char &ch : d) if (ch == '\\') ch = '/';
    for (int up = 0; up < 12; up++) {
        size_t k = d.find_last_of('/');
        if (k == std::string::npos) break;
        d.resize(k);
        for (const char *rel : {"/DOCUMENTS/Songlengths.md5", "/Songlengths.md5", "/C64Music/DOCUMENTS/Songlengths.md5"}) {
            std::string p = d + rel;
            if (FILE *f = fopen(p.c_str(), "rb")) { fclose(f); return p; }
        }
    }
    return "";
}

static int do_sid(std::vector<unsigned char> &data, const char *path, bool pcm) {
    SidTune tune(data.data(), (uint_least32_t)data.size());
    if (!tune.getStatus()) return 4;
    tune.selectSong(0);                                    // 0 = the tune's start song
    const SidTuneInfo *ti = tune.getInfo();
    double dur = SID_DEFAULT;
    std::string sl = find_songlengths(path);
    if (!sl.empty()) {
        SidDatabase db;
        if (db.open(sl.c_str())) {
            int_least32_t ms = db.lengthMs(tune);
            if (ms > 0) dur = ms / 1000.0;
        }
    }
    {
        std::string title = ti->numberOfInfoStrings() > 0 ? latin1_to_utf8(ti->infoString(0)) : "";
        std::string artist = ti->numberOfInfoStrings() > 1 ? latin1_to_utf8(ti->infoString(1)) : "";
        put_info(dur, title, artist, pcm);
        if (!pcm) return 0;
    }
    sidplayfp eng;
    SIDLiteBuilder sb("zjchip");
    SidConfig cfg = eng.config();
    cfg.frequency = RATE;
    cfg.sidEmulation = &sb;
    if (!eng.config(cfg)) { fprintf(stderr, "zjchip: %s\n", eng.error()); return 5; }
    if (!eng.load(&tune)) { fprintf(stderr, "zjchip: %s\n", eng.error()); return 5; }
    eng.initMixer(true);
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    const unsigned long long total = (unsigned long long)(dur * RATE);
    const unsigned long long fade = (unsigned long long)(SID_FADE * RATE);
    unsigned long long done = 0;
    std::vector<short> buf(1 << 16);
    int idle = 0;                                          // calls in a row with no sound out
    while (done < total) {
        int n = eng.play(20000);                           // ~20 ms of C64 cycles
        if (n < 0) { fprintf(stderr, "zjchip: %s\n", eng.error()); return 5; }
        if (n > 0 && (size_t)n * 2 > buf.size()) buf.resize((size_t)n * 2);
        unsigned got = n > 0 ? eng.mix(buf.data(), (unsigned)n) : 0;   // stereo: samples*2 shorts
        if (got < 2) {                                     // nothing made: a tune that never plays ends here
            if (++idle > 500) { fprintf(stderr, "zjchip: the tune makes no sound\n"); return 5; }
            continue;
        }
        idle = 0;
        size_t frames = got / 2;
        if (done + frames > total) frames = (size_t)(total - done);
        for (size_t i = 0; i < frames; i++) {             // fade out over the last SID_FADE seconds
            unsigned long long at = done + i;
            if (at + fade > total) {
                double g = (double)(total - at) / (double)fade;
                buf[2 * i] = (short)(buf[2 * i] * g);
                buf[2 * i + 1] = (short)(buf[2 * i + 1] * g);
            }
        }
        if (!write_out(buf.data(), frames)) break;
        done += frames;
    }
    fflush(stdout);
    return 0;
}

static std::string ext_of(const char *path) {
    const char *dot = strrchr(path, '.');
    std::string e = dot ? dot + 1 : "";
    for (char &ch : e) ch = (char)tolower((unsigned char)ch);
    return e;
}

int main(int argc, char **argv) {
    if (argc < 3 || (strcmp(argv[1], "info") && strcmp(argv[1], "pcm"))) {
        fprintf(stderr, "usage: zjchip info|pcm <file|-> [--type vgm|sid]\n");
        return 2;
    }
    const char *path = argv[2];
    std::string type;
    for (int i = 3; i + 1 < argc; i++)
        if (!strcmp(argv[i], "--type")) type = argv[i + 1];
    std::vector<unsigned char> data;
    if (!read_all(path, data)) { fprintf(stderr, "zjchip: cannot read %s\n", path); return 3; }
    if (type.empty()) {
        if (data.size() >= 4 && (!memcmp(data.data(), "PSID", 4) || !memcmp(data.data(), "RSID", 4))) type = "sid";
        else type = ext_of(path) == "sid" ? "sid" : "vgm";
    }
    bool pcm = !strcmp(argv[1], "pcm");
    int r = type == "sid" ? do_sid(data, path, pcm) : do_vgm(data, pcm);
    if (r == 4) fprintf(stderr, "zjchip: not a playable %s file: %s\n", type.c_str(), path);
    return r;
}
