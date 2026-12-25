// zjchip: chip-music decoder helper for ZeroJ (a separate GPL program, see src/zjchip/README.md).
//   zjchip info <file|-> [--type vgm|sid|mid]   one JSON line: {"duration": s, "title": "", "artist": ""}
//   zjchip pcm  <file|-> [--type vgm|sid|mid] [--sf2 FILE]   raw s16le stereo 44100 Hz on stdout until the end
// VGM/VGZ/S98/DRO/GYM through libvgm (looped tracks: 2 loops + 8 s fade), SID through libsidplayfp
// with the SIDLite engine (length from HVSC Songlengths.md5 found above the file, else 180 s, 2 s fade),
// MIDI (.mid/.midi/.kar) through TinySoundFont with a General MIDI SoundFont (--sf2, $ZJCHIP_SF2, else
// the system's /usr/share/sounds/sf2: Debian's timgm6mb-soundfont; a system file over 32 MB is skipped).
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <algorithm>
#include <thread>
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
#include "utils/FileLoader.h"

#include "sidplayfp/sidplayfp.h"
#include "sidplayfp/SidTune.h"
#include "sidplayfp/SidTuneInfo.h"
#include "sidplayfp/SidConfig.h"
#include "sidplayfp/SidInfo.h"
#include "utils/SidDatabase.h"
#include "builders/sidlite-builder/sidlite.h"

#include "gme/gme.h"
extern "C" {
#include "kssplay.h"
}

#define TSF_IMPLEMENTATION
#include "tsf.h"
// SysEx kept for the MT-32 (its songs set up the synth with Roland SysEx): tml stores a handle into this table.
// A copy: tml reads each track into a buffer it frees after parsing
static std::vector<std::vector<unsigned char>> g_sysex;
static unsigned short zj_sysex_hook(const unsigned char *p, int len, int status) {
    if (status != 0xF0 || len <= 0 || len > 65536 || g_sysex.size() >= 65535) return 0xFFFF;
    g_sysex.emplace_back(p, p + len);
    return (unsigned short)(g_sysex.size() - 1);
}
#define TML_SYSEX_HOOK zj_sysex_hook
#define TML_IMPLEMENTATION
#include "tml.h"
#include "mt32emu.h"

static const unsigned RATE = 44100;
static const double SID_DEFAULT = 180.0, SID_FADE = 2.0, VGM_FADE = 8.0, MID_TAIL = 2.0, GME_FADE = 8.0;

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

// A sample ROM a chip needs that the file does not carry (the OPL4's yrw801.rom): the user's own copy,
// beside the file or in a folder above it, else in ~/.config/cardputerzero/roms. Not shipped (Yamaha's).
static std::vector<std::string> rom_dirs(const char *path) {
    std::vector<std::string> dirs;
    if (path && strcmp(path, "-")) {
        std::string d = path;
        for (char &ch : d) if (ch == '\\') ch = '/';
        for (int up = 0; up < 12; up++) {
            size_t k = d.find_last_of('/');
            if (k == std::string::npos) { dirs.push_back("."); break; }   // a relative path ends in the working folder
            d.resize(k);
            dirs.push_back(d.empty() ? "/" : d);
            if (d.empty()) break;
        }
    }
    if (const char *h = getenv("HOME")) dirs.push_back(std::string(h) + "/.config/cardputerzero/roms");
    return dirs;
}

static DATA_LOADER *rom_request(void *param, PlayerBase *, const char *name) {
    for (const std::string &d : rom_dirs((const char *)param)) {
        std::string f = d + "/" + name;
        FILE *t = fopen(f.c_str(), "rb");
        if (!t) continue;
        fclose(t);
        DATA_LOADER *dl = FileLoader_Init(f.c_str());
        if (!dl) continue;
        DataLoader_SetPreloadBytes(dl, 0);
        if (DataLoader_Load(dl)) { DataLoader_Deinit(dl); continue; }
        return dl;
    }
    return NULL;
}

static int do_vgm(std::vector<unsigned char> &data, const char *path, bool pcm) {
    PlayerA player;
    player.RegisterPlayerEngine(new VGMPlayer);
    player.RegisterPlayerEngine(new S98Player);
    player.RegisterPlayerEngine(new DROPlayer);
    player.RegisterPlayerEngine(new GYMPlayer);
    player.SetFileReqCallback(rom_request, (void *)path);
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

// ---------------------------------------------------------------- MIDI

static std::string mid_title(const std::vector<unsigned char> &d) {
    // the first track's name (meta FF 03) among the meta events at the head of the first MTrk chunk, as most
    // sequencers write the song title; events are walked one by one so a delta time cannot pass for a meta
    size_t i = 0;
    while (i + 8 <= d.size() && memcmp(&d[i], "MTrk", 4)) {
        size_t n = (size_t)d[i + 4] << 24 | d[i + 5] << 16 | d[i + 6] << 8 | d[i + 7];
        if (n > d.size()) return "";
        i += 8 + n;
    }
    if (i + 8 > d.size()) return "";
    size_t end = i + 8 + ((size_t)d[i + 4] << 24 | d[i + 5] << 16 | d[i + 6] << 8 | d[i + 7]);
    if (end > d.size()) end = d.size();
    auto vlq = [&](size_t &k, size_t &v) {
        v = 0;
        for (int b = 0; b < 4; b++) {
            if (k >= end) return false;
            v = v << 7 | (d[k] & 0x7F);
            if (!(d[k++] & 0x80)) return true;
        }
        return false;
    };
    for (size_t k = i + 8, v, len; k < end; ) {
        if (!vlq(k, v) || k >= end) return "";                 // delta time
        unsigned char st = d[k++];
        if (st == 0xFF) {
            if (k >= end) return "";
            unsigned char type = d[k++];
            if (!vlq(k, len) || k + len > end) return "";
            if (type == 0x03 && len > 0 && len <= 200) {
                std::string t((const char *)&d[k], len);
                while (!t.empty() && (unsigned char)t.back() <= ' ') t.pop_back();
                return latin1_to_utf8(t.c_str());
            }
            k += len;
        } else if (st == 0xF0 || st == 0xF7) {
            if (!vlq(k, len) || k + len > end) return "";
            k += len;
        } else {
            return "";                                         // the notes start: no name at the head
        }
    }
    return "";
}

static std::string find_sf2(const char *given) {
    // a file named by --sf2 or $ZJCHIP_SF2 is used as it is; a system one only up to 32 MB, as tsf holds the
    // samples as floats (twice the file) and a full-size GM set (FluidR3 is 141 MB) would starve the decks
    const char *env = getenv("ZJCHIP_SF2");
    const char *list[] = {given, env, "/usr/share/sounds/sf2/TimGM6mb.sf2", "/usr/share/sounds/sf2/default-GM.sf2",
                          "/usr/share/soundfonts/default.sf2", "/usr/share/sounds/sf2/FluidR3_GM.sf2"};
    for (int n = 0; n < (int)(sizeof list / sizeof *list); n++) {
        const char *p = list[n];
        if (!p || !*p) continue;
        FILE *f = fopen(p, "rb");
        if (!f) continue;
        long size = fseek(f, 0, SEEK_END) ? -1 : ftell(f);
        fclose(f);
        if (n < 2 || (size > 0 && size <= 32L * 1024 * 1024)) return p;
    }
    return "";
}

// ---------------------------------------------------------------- MT-32 (munt mt32emu)
// Songs made for the Roland MT-32 / CM-32L (Sierra, LucasArts, the 1987-91 PC games) set the synth up with
// Roland SysEx and sound wrong on a General MIDI SoundFont. Played through mt32emu with the user's own ROMs
// (Roland's, not shipped), found where the OPL4's ROM is: beside the file, above it, ~/.config/cardputerzero/roms.

static bool mt32_sysex(const std::vector<unsigned char> &x) {   // Roland, model MT-32/CM-32L (0x16)
    return x.size() >= 4 && x[0] == 0x41 && x[1] <= 0x1F && x[2] == 0x16;
}

struct Mt32Roms {
    std::vector<unsigned char> ctrl, pcm;
    std::string name;
};

static bool read_small(const std::string &f, std::vector<unsigned char> &out) {
    FILE *t = fopen(f.c_str(), "rb");
    if (!t) return false;
    out.clear();
    unsigned char buf[65536];
    size_t n;
    while ((n = fread(buf, 1, sizeof buf, t)) > 0 && out.size() <= (2u << 20)) out.insert(out.end(), buf, buf + n);
    fclose(t);
    return out.size() >= 32768 && out.size() <= (2u << 20);
}

static bool find_mt32_roms(const char *path, Mt32Roms &r) {
    static const char *pairs[][2] = {
        {"ctrl_mt32_1_07.rom", "pcm_mt32.rom"}, {"ctrl_mt32_1_06.rom", "pcm_mt32.rom"},
        {"ctrl_mt32_1_05.rom", "pcm_mt32.rom"}, {"ctrl_mt32_1_04.rom", "pcm_mt32.rom"},
        {"MT32_CONTROL.ROM", "MT32_PCM.ROM"}, {"mt32_control.rom", "mt32_pcm.rom"},
        {"ctrl_cm32l_1_02.rom", "pcm_cm32l.rom"}, {"ctrl_cm32l_1_00.rom", "pcm_cm32l.rom"},
        {"CM32L_CONTROL.ROM", "CM32L_PCM.ROM"}, {"cm32l_control.rom", "cm32l_pcm.rom"},
    };
    for (const std::string &d : rom_dirs(path))
        for (auto &pr : pairs)
            if (read_small(d + "/" + pr[0], r.ctrl) && read_small(d + "/" + pr[1], r.pcm)) {
                r.name = pr[0];
                return true;
            }
    return false;
}

struct QuietReport : MT32Emu::ReportHandler {   // the default one prints to stdout: the PCM goes there
    void printDebug(const char *, va_list) override {}
    void showLCDMessage(const char *) override {}
};

static int play_mt32(tml_message *first, Mt32Roms &roms, double dur) {
    using namespace MT32Emu;
    QuietReport quiet;
    ArrayFile cf(roms.ctrl.data(), roms.ctrl.size()), pf(roms.pcm.data(), roms.pcm.size());
    const ROMImage *ci = ROMImage::makeROMImage(&cf), *pi = ROMImage::makeROMImage(&pf);
    Synth synth(&quiet);
    bool ok = ci && pi && ci->getROMInfo() && pi->getROMInfo() && synth.open(*ci, *pi, AnalogOutputMode_COARSE);
    if (!ok) {
        fprintf(stderr, "zjchip: MT-32 ROMs not usable: %s\n", roms.name.c_str());
        if (ci) ROMImage::freeROMImage(ci);
        if (pi) ROMImage::freeROMImage(pi);
        return 6;
    }
    synth.setOutputGain(1.41f);                            // +3 dB: as it comes, -22 LUFS / -9 dBFS peak on a full song;
    synth.setReverbOutputGain(1.41f);                      // +6 dB clipped some (0 dBFS)
    {
        SampleRateConverter src(synth, RATE, SamplerateConversionQuality_FAST);
#ifdef _WIN32
        _setmode(_fileno(stdout), _O_BINARY);
#endif
        const unsigned long long total = (unsigned long long)(dur * RATE);
        const int BLOCK = 64;
        std::vector<short> out(2048 * 2);
        std::vector<unsigned char> sx;
        size_t fill = 0;
        tml_message *m = first;
        double ms = 0;
        auto msg = [&](unsigned int w) { if (!synth.playMsg(w)) { synth.flushMIDIQueue(); synth.playMsg(w); } };
        for (unsigned long long done = 0; done < total; ) {
            int n = (int)(total - done < (unsigned long long)BLOCK ? total - done : BLOCK);
            for (ms += n * (1000.0 / RATE); m && ms >= m->time; m = m->next) {
                unsigned int ch = m->channel & 15;
                switch ((unsigned char)m->type) {
                case TML_NOTE_ON: msg(0x90 | ch | (m->key & 127) << 8 | (m->velocity & 127) << 16); break;
                case TML_NOTE_OFF: msg(0x80 | ch | (m->key & 127) << 8); break;
                case TML_KEY_PRESSURE: msg(0xA0 | ch | (m->key & 127) << 8 | (m->key_pressure & 127) << 16); break;
                case TML_CONTROL_CHANGE: msg(0xB0 | ch | (m->control & 127) << 8 | (m->control_value & 127) << 16); break;
                case TML_PROGRAM_CHANGE: msg(0xC0 | ch | (m->program & 127) << 8); break;
                case TML_CHANNEL_PRESSURE: msg(0xD0 | ch | (m->channel_pressure & 127) << 8); break;
                case TML_PITCH_BEND: msg(0xE0 | ch | (m->pitch_bend & 127) << 8 | (m->pitch_bend >> 7 & 127) << 16); break;
                case 0xF0:
                    if (m->pitch_bend < g_sysex.size()) {
                        auto &x = g_sysex[m->pitch_bend];
                        sx.assign(1, 0xF0);
                        sx.insert(sx.end(), x.begin(), x.end());
                        if (sx.back() != 0xF7) sx.push_back(0xF7);
                        if (!synth.playSysex(sx.data(), (Bit32u)sx.size())) { synth.flushMIDIQueue(); synth.playSysex(sx.data(), (Bit32u)sx.size()); }
                    }
                    break;
                }
            }
            src.getOutputSamples(&out[fill], n);
            fill += n * 2;
            done += n;
            if (fill + BLOCK * 2 > out.size() || done == total) {
                if (!write_out(out.data(), fill / 2)) break;
                fill = 0;
            }
        }
    }
    synth.close();
    ROMImage::freeROMImage(ci);
    ROMImage::freeROMImage(pi);
    fflush(stdout);
    return 0;
}

static int do_mid(std::vector<unsigned char> &data, const char *path, const char *sf2arg, const std::string &synth, bool pcm) {
    g_sysex.clear();
    tml_message *first = tml_load_memory(data.data(), (int)data.size());
    if (!first) return 4;
    unsigned int len_ms = 0;
    int notes = 0;
    tml_get_info(first, NULL, NULL, &notes, NULL, &len_ms);
    if (notes <= 0) { tml_free(first); return 4; }
    double dur = len_ms / 1000.0 + MID_TAIL;
    put_info(dur, mid_title(data), "", pcm);
    if (!pcm) { tml_free(first); return 0; }
    // auto: the MT-32 when the song talks to one (Roland MT-32 SysEx) and the ROMs are there, else General MIDI
    bool want = synth == "mt32" || (synth != "gm" && std::any_of(g_sysex.begin(), g_sysex.end(), mt32_sysex));
    Mt32Roms roms;
    if (want && find_mt32_roms(path, roms)) {
        int r = play_mt32(first, roms, dur);
        if (r != 6) { tml_free(first); return r; }
    }
    std::string sf2 = find_sf2(sf2arg);
    tsf *f = sf2.empty() ? NULL : tsf_load_filename(sf2.c_str());
    if (!f) {
        fprintf(stderr, "zjchip: no General MIDI SoundFont (install timgm6mb-soundfont)\n");
        tml_free(first);
        return 6;
    }
    tsf_set_output(f, TSF_STEREO_INTERLEAVED, RATE, -12.0f);  // GM songs stack many voices (ZeroJ levels each track)
    tsf_set_max_voices(f, 96);
    for (int ch = 0; ch < 16; ch++) tsf_channel_set_presetnumber(f, ch, 0, ch == 9);
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    const unsigned long long total = (unsigned long long)(dur * RATE);
    const int BLOCK = 64;                                  // events land on 1.5 ms steps, as the tsf example
    std::vector<float> fb(BLOCK * 2);
    std::vector<short> out(2048 * 2);
    size_t fill = 0;
    tml_message *m = first;
    double ms = 0;
    for (unsigned long long done = 0; done < total; ) {
        int n = (int)(total - done < (unsigned long long)BLOCK ? total - done : BLOCK);
        for (ms += n * (1000.0 / RATE); m && ms >= m->time; m = m->next) {
            switch (m->type) {
            case TML_PROGRAM_CHANGE: tsf_channel_set_presetnumber(f, m->channel, m->program, m->channel == 9); break;
            case TML_NOTE_ON: tsf_channel_note_on(f, m->channel, m->key, m->velocity / 127.0f); break;
            case TML_NOTE_OFF: tsf_channel_note_off(f, m->channel, m->key); break;
            case TML_PITCH_BEND: tsf_channel_set_pitchwheel(f, m->channel, m->pitch_bend); break;
            case TML_CONTROL_CHANGE: tsf_channel_midi_control(f, m->channel, m->control, m->control_value); break;
            }
        }
        tsf_render_float(f, fb.data(), n, 0);
        for (int i = 0; i < n * 2; i++) {
            float v = fb[i] * 32767.0f;
            out[fill++] = (short)(v > 32767.0f ? 32767 : v < -32768.0f ? -32768 : v);
        }
        done += n;
        if (fill == out.size() || done == total) {
            if (!write_out(out.data(), fill / 2)) break;
            fill = 0;
        }
    }
    tsf_close(f);
    tml_free(first);
    fflush(stdout);
    return 0;
}

// ---------------------------------------------------------------- game-music-emu (multi-tune files)
// NSF/NSFE (NES), KSS (MSX, Game Gear, SMS: played by libkss, below), GBS (Game Boy), HES (PC Engine), SPC (SNES), AY, SAP. One file holds
// many tunes: --track picks one (0-based). --len/--fade (s) come from the tune's NEZplug .m3u line when ZeroJ has
// one; else the file's own length, else 150 s; then an 8 s fade.

static bool valid_utf8(const char *s) {
    for (const unsigned char *p = (const unsigned char *)s; p && *p; ) {
        int n = *p < 0x80 ? 0 : (*p >> 5) == 6 ? 1 : (*p >> 4) == 14 ? 2 : (*p >> 3) == 30 ? 3 : -1;
        if (n < 0) return false;
        for (p++; n--; p++) if ((*p & 0xC0) != 0x80) return false;
    }
    return true;
}

static std::string gme_text(const char *s) { return valid_utf8(s) ? std::string(s ? s : "") : latin1_to_utf8(s); }

static bool is_gme(const std::vector<unsigned char> &d) {   // the formats built in (VGM/VGZ/GYM are libvgm's)
    if (d.size() < 4) return false;
    std::string t = gme_identify_header(d.data());
    return t == "AY" || t == "GBS" || t == "HES" || t == "KSS" || t == "NSF" || t == "NSFE" || t == "SAP" || t == "SPC";
}

// KSS plays through libkss, not game-music-emu: gme has no MSX FM (MSX-MUSIC OPLL, MSX-AUDIO), and a quarter of
// KSS rips use it. gme still lists a KSS's tunes (its count rules match NEZplug's).
static int do_kss(std::vector<unsigned char> &data, bool pcm, int track, double len, double fade) {
    KSS *kss = KSS_bin2kss(data.data(), (uint32_t)data.size(), "zjchip.kss");
    if (!kss) return 4;
    if (track < 0 || track > 255) { KSS_delete(kss); return 4; }
    if (len <= 0) len = 150.0;                    // gme's default for a tune with no length
    if (fade < 0) fade = GME_FADE;
    double dur = len + fade;
    put_info(dur, "", "", pcm);
    if (!pcm) { KSS_delete(kss); return 0; }
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    KSSPLAY *kp = KSSPLAY_new(RATE, 2, 16);
    if (!kp) { KSS_delete(kss); return 4; }
    KSSPLAY_set_data(kp, kss);
    KSSPLAY_reset(kp, (uint32_t)track, 0);
    KSSPLAY_set_silent_limit(kp, 0xFFFFFFFFu);    // the length is ours: a quiet bar is not the end
    const unsigned long long total = (unsigned long long)(dur * RATE), fade_at = (unsigned long long)(len * RATE);
    std::vector<short> buf(2048 * 2);
    bool fading = false;
    for (unsigned long long done = 0; done < total; ) {
        if (!fading && done >= fade_at) { KSSPLAY_fade_start(kp, (uint32_t)(fade * 1000)); fading = true; }
        unsigned long long left = (fading ? total : fade_at) - done;
        int n = (int)(left < 2048 ? left : 2048);
        KSSPLAY_calc(kp, buf.data(), (uint32_t)n);
        if (!write_out(buf.data(), n)) break;
        done += n;
    }
    KSSPLAY_delete(kp);
    KSS_delete(kss);
    fflush(stdout);
    return 0;
}

// A KSS has no tune count (a KSSX may): its 256 slots are mostly empty. kss_heard() runs a tune's first seconds
// on the Z80 alone (no sound rendered, so it is quick) and watches the chip writes for a note or a volume
// going on: PSG volume, SN76489 volume, SCC volume, OPLL / MSX-AUDIO / SMS FM key-on.
struct KssProbe {
    int psg_reg = 0, opll_reg = 0, opl_reg = 0, smsfm_reg = 0;
    unsigned char psg[16] = {0, 0, 0, 0, 0, 0, 0, 0x3F}, scc_vol[5] = {0}, scc_on = 0;
    bool heard = false;
    void psg_check() {                            // a channel with a volume and its tone or noise on (reg 7: 0 = on)
        for (int c = 0; c < 3; c++)
            if ((psg[8 + c] & 0x1F) && ((~psg[7] >> c) & 1 || (~psg[7] >> (c + 3)) & 1)) heard = true;
    }
    void scc_check() {
        for (int c = 0; c < 5; c++) if (scc_vol[c] && (scc_on >> c & 1)) heard = true;
    }
};

static void kss_io(void *ctx, uint32_t a, uint32_t d) {
    KssProbe &p = *(KssProbe *)ctx;
    switch (a & 0xFF) {
    case 0xA0: p.psg_reg = d & 0x0F; break;
    case 0xA1: p.psg[p.psg_reg] = (unsigned char)d; p.psg_check(); break;
    case 0x7C: p.opll_reg = d & 0x3F; break;
    case 0x7D: if ((p.opll_reg >= 0x20 && p.opll_reg <= 0x28 && (d & 0x10)) || (p.opll_reg == 0x0E && (d & 0x20) && (d & 0x1F)))
                   p.heard = true; break;
    case 0xF0: p.smsfm_reg = d & 0x3F; break;
    case 0xF1: if ((p.smsfm_reg >= 0x20 && p.smsfm_reg <= 0x28 && (d & 0x10)) || (p.smsfm_reg == 0x0E && (d & 0x20) && (d & 0x1F)))
                   p.heard = true; break;
    case 0xC0: p.opl_reg = d & 0xFF; break;
    case 0xC1: if ((p.opl_reg >= 0xB0 && p.opl_reg <= 0xB8 && (d & 0x20)) || (p.opl_reg == 0xBD && (d & 0x20) && (d & 0x1F)))
                   p.heard = true; break;
    case 0x7E: case 0x7F: if ((d & 0x90) == 0x90 && (d & 0x0F) != 0x0F) p.heard = true; break;   // SN76489 volume < off
    }
}

static void kss_mem(void *ctx, uint32_t a, uint32_t d) {
    KssProbe &p = *(KssProbe *)ctx;
    if (a >= 0x988A && a <= 0x988E) { p.scc_vol[a - 0x988A] = d & 0x0F; p.scc_check(); }            // SCC
    else if (a == 0x988F) { p.scc_on = (unsigned char)d; p.scc_check(); }
    else if (a >= 0xB8AA && a <= 0xB8AE) { p.scc_vol[a - 0xB8AA] = d & 0x0F; p.scc_check(); }      // SCC+
    else if (a == 0xB8AF) { p.scc_on = (unsigned char)d; p.scc_check(); }
}

// Which slots make a sound in their first 3 s. Fast pass (loud = false): only watch the chip writes.
// Slow pass (loud = true): also synthesize and want a swing in the output, for drivers that set every
// voice up even in an empty slot (Aleste 2).
static void kss_probe_range(std::vector<unsigned char> data, int from, int step, bool loud, std::vector<char> *out) {
    KSS *kss = KSS_bin2kss(data.data(), (uint32_t)data.size(), "zjchip.kss");   // each thread its own copy
    if (!kss) return;
    const unsigned PROBE_RATE = 2000;             // the Z80 runs in steps of one sample: few samples, few steps
    KSSPLAY *kp = KSSPLAY_new(PROBE_RATE, 1, 16);
    if (!kp) { KSS_delete(kss); return; }
    KSSPLAY_set_data(kp, kss);
    for (int i = from; i < (int)out->size(); i += step) {
        KssProbe p;
        KSSPLAY_set_iowrite_handler(kp, &p, kss_io);    // kept over the reset: the tune's init counts too
        KSSPLAY_set_memwrite_handler(kp, &p, kss_mem);
        KSSPLAY_reset(kp, (uint32_t)i, 0);
        bool yes = false;
        for (int t = 0; t < 6 && !yes; t++) {     // up to 3 s
            if (!loud) { KSSPLAY_calc_silent(kp, PROBE_RATE / 2); yes = p.heard; continue; }
            int16_t buf[PROBE_RATE / 2];
            KSSPLAY_calc(kp, buf, PROBE_RATE / 2);
            if (!p.heard) continue;
            int lo = 32767, hi = -32768;
            for (int16_t v : buf) { lo = v < lo ? v : lo; hi = v > hi ? v : hi; }
            yes = hi - lo > 256;
        }
        (*out)[i] = yes;
    }
    KSSPLAY_delete(kp);
    KSS_delete(kss);
}

static std::vector<char> kss_probe(std::vector<unsigned char> &data, int count, bool loud) {
    std::vector<char> h(count, 0);                // the Z80 runs for up to 3 s of every slot: 4 cores
    std::vector<std::thread> th;
    for (int k = 0; k < 4; k++) th.emplace_back(kss_probe_range, data, k, 4, loud, &h);
    for (auto &t : th) t.join();
    return h;
}

static std::vector<bool> kss_heard(std::vector<unsigned char> &data, int count) {
    KSSPLAY *warm = KSSPLAY_new(2000, 1, 16);     // the chip cores' shared tables, made before the threads
    if (warm) KSSPLAY_delete(warm);
    std::vector<char> h = kss_probe(data, count, false);
    if (count >= 64 && std::count(h.begin(), h.end(), 1) * 10 >= count * 9)
        h = kss_probe(data, count, true);         // nearly every slot "plays": listen to the output instead
    std::vector<bool> r(h.begin(), h.end());
    if (std::find(r.begin(), r.end(), true) == r.end())
        r.assign(count, true);                    // nothing seen: a driver this does not understand; list all
    return r;
}

static int do_gme(std::vector<unsigned char> &data, bool pcm, bool list, int track, double len, double fade) {
    if (!list && (!memcmp(data.data(), "KSCC", 4) || !memcmp(data.data(), "KSSX", 4)))
        return do_kss(data, pcm, track, len, fade);
    Music_Emu *emu = NULL;
    if (gme_open_data(data.data(), (long)data.size(), &emu, RATE) || !emu) return 4;
    int count = gme_track_count(emu);
    if (list) {                                   // one line: {"tunes": [{"title", "artist", "duration"}, ...]}
        std::string o = "{\"tunes\": [";
        bool kss = !memcmp(data.data(), "KSCC", 4) || !memcmp(data.data(), "KSSX", 4), first = true;
        std::vector<bool> heard = kss ? kss_heard(data, count) : std::vector<bool>(count, true);
        for (int i = 0; i < count; i++) {
            gme_info_t *in = NULL;
            if (!heard[i] || gme_track_info(emu, &in, i)) continue;
            char b[64];
            snprintf(b, sizeof b, "%.3f", in->play_length / 1000.0 + (in->fade_length > 0 ? in->fade_length / 1000.0 : GME_FADE));
            o += std::string(first ? "" : ", ") + "{\"track\": " + std::to_string(i) + ", \"title\": " +
                 json_str(gme_text(in->song)) + ", \"game\": " + json_str(gme_text(in->game)) +
                 ", \"artist\": " + json_str(gme_text(in->author)) + ", \"duration\": " + b + "}";
            gme_free_info(in);
            first = false;
        }
        printf("%s]}\n", o.c_str());
        gme_delete(emu);
        return 0;
    }
    if (track < 0 || track >= count) { gme_delete(emu); return 4; }
    gme_info_t *in = NULL;
    if (gme_track_info(emu, &in, track)) { gme_delete(emu); return 4; }
    if (len <= 0) len = in->play_length / 1000.0;
    if (fade < 0) fade = in->fade_length > 0 && in->length > 0 ? in->fade_length / 1000.0 : GME_FADE;
    std::string title = gme_text(in->song), artist = gme_text(in->author);
    if (title.empty()) title = gme_text(in->game);
    gme_free_info(in);
    double dur = len + fade;
    put_info(dur, title, artist, pcm);
    if (!pcm) { gme_delete(emu); return 0; }
#ifdef _WIN32
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    gme_ignore_silence(emu, 1);                   // the length is ours: a quiet bar is not the end
    if (gme_start_track(emu, track)) { gme_delete(emu); return 4; }
    gme_set_fade_msecs(emu, (int)(len * 1000), (int)(fade * 1000));
    const unsigned long long total = (unsigned long long)(dur * RATE);
    std::vector<short> buf(2048 * 2);
    for (unsigned long long done = 0; done < total; ) {
        int n = (int)(total - done < 2048 ? total - done : 2048);
        if (gme_play(emu, n * 2, buf.data())) break;
        if (!write_out(buf.data(), n)) break;
        done += n;
    }
    gme_delete(emu);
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
    if (argc < 3 || (strcmp(argv[1], "info") && strcmp(argv[1], "pcm") && strcmp(argv[1], "tunes"))) {
        fprintf(stderr, "usage: zjchip info|pcm|tunes <file|-> [--type vgm|sid|mid|gme] [--sf2 FILE] [--synth auto|gm|mt32]"
                        " [--track N] [--len S] [--fade S]\n");
        return 2;
    }
    const char *path = argv[2];
    std::string type;
    const char *sf2 = NULL;
    std::string synth = "auto";
    int track = 0;
    double len = 0, fade = -1;
    for (int i = 3; i + 1 < argc; i++) {
        if (!strcmp(argv[i], "--type")) type = argv[i + 1];
        else if (!strcmp(argv[i], "--sf2")) sf2 = argv[i + 1];
        else if (!strcmp(argv[i], "--synth")) synth = argv[i + 1];
        else if (!strcmp(argv[i], "--track")) track = atoi(argv[i + 1]);
        else if (!strcmp(argv[i], "--len")) len = atof(argv[i + 1]);
        else if (!strcmp(argv[i], "--fade")) fade = atof(argv[i + 1]);
    }
    if (!(len >= 0 && len < 36000)) len = 0;                 // NaN or silly: the file's own length
    if (!(fade < 600)) fade = -1;
    std::vector<unsigned char> data;
    if (!read_all(path, data)) { fprintf(stderr, "zjchip: cannot read %s\n", path); return 3; }
    if (type.empty()) {
        std::string e = ext_of(path);
        if (data.size() >= 4 && (!memcmp(data.data(), "PSID", 4) || !memcmp(data.data(), "RSID", 4))) type = "sid";
        else if (data.size() >= 4 && !memcmp(data.data(), "MThd", 4)) type = "mid";
        else if (is_gme(data)) type = "gme";
        else type = e == "sid" ? "sid" : (e == "mid" || e == "midi" || e == "kar") ? "mid" : "vgm";
    }
    bool pcm = !strcmp(argv[1], "pcm"), list = !strcmp(argv[1], "tunes");
    if (list && type != "gme") { fprintf(stderr, "zjchip: tunes is for multi-tune files: %s\n", path); return 4; }
    int r = type == "sid" ? do_sid(data, path, pcm) : type == "mid" ? do_mid(data, path, sf2, synth, pcm) :
            type == "gme" ? do_gme(data, pcm, list, track, len, fade) : do_vgm(data, path, pcm);
    if (r == 4) fprintf(stderr, "zjchip: not a playable %s file: %s\n", type.c_str(), path);
    return r;
}
