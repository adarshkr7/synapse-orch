/* The quick version of helper.py: passes one hook call to Synapse and prints the answer.

   Usage: synapse-hook DATA_FOLDER CLI EVENT, where the name of a folder in PROJECTS is enough

   Anything unusual is left to helper.py, which gets the same input. Compiled
   by `synapse connect`, with PYTHON, HELPER and PROJECTS set to the paths to use. */

#ifdef _WIN32
#include <winsock2.h>
#include <fcntl.h>
#include <io.h>
#include <process.h>
#include <windows.h>
#define popen _popen
#define pclose _pclose
#define getppid() 0
#define getpid _getpid
#define WRITE "wb"
#else
#include <arpa/inet.h>
#include <netinet/in.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#define SOCKET int
#define closesocket close
#define WRITE "w"
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static char *input;
static size_t size;

static char *read_all(FILE *file, size_t *length) {
    size_t room = 65536, used = 0, n;
    char *text = malloc(room + 1);
    while (text && (n = fread(text + used, 1, room - used, file)) > 0)
        if ((used += n) == room) text = realloc(text, (room *= 2) + 1);
    if (!text) exit(2);
    text[used] = 0;
    *length = used;
    return text;
}

/* The value of a field of the outermost object, if it is plain text, as session ids are.
   Fields further inside are ignored: a tool may have an argument with the same name. */
static int find(const char *p, const char *name, char *out, size_t room) {
    int depth = 0;
    size_t length = strlen(name), n = 0;
    for (; *p; p++) {
        const char *from = p + 1;
        if (*p == '{' || *p == '[') depth++;
        if (*p == '}' || *p == ']') depth--;
        if (*p != '"') continue;
        for (p++; *p && *p != '"'; p++)
            if (*p == '\\' && p[1]) p++;
        if (!*p) return 0;
        if (depth != 1 || (size_t)(p - from) != length || strncmp(from, name, length)) continue;
        for (from = p + 1; *from && strchr(" \t\r\n", *from); from++) {}
        if (*from != ':') continue;
        for (from++; *from && strchr(" \t\r\n", *from); from++) {}
        if (*from++ != '"') return 0;
        while (n + 1 < room && *from && (strchr("-_.", *from) || (*from >= '0' && *from <= '9') || ((*from | 32) >= 'a' && (*from | 32) <= 'z'))) out[n++] = *from++;
        out[n] = 0;
        return *from == '"' && n > 0;
    }
    return 0;
}

static int slowly(char **v) {
    char line[8192];
    int code;
    FILE *to;
#ifdef _WIN32
    snprintf(line, sizeof line, "\"\"%s\" -I -S \"%s\" \"%s\" %s %s\"", PYTHON, HELPER, v[1], v[2], v[3]);
#else
    snprintf(line, sizeof line, "'%s' -I -S '%s' '%s' %s %s", PYTHON, HELPER, v[1], v[2], v[3]);
#endif
    if (!(to = popen(line, WRITE))) return 2;
    fwrite(input, 1, size, to);
    code = pclose(to);
#ifndef _WIN32
    code = WIFEXITED(code) ? WEXITSTATUS(code) : 2;
#endif
    return code;
}

int main(int n, char **v) {
    char session[200], path[4096], data[4096], where[1024], secret[100], head[1024], *reply = 0, *text;
    size_t used = 0, room = 0, wanted;
    int port, got;
    FILE *file;
    SOCKET s;
    struct sockaddr_in to = {0};
    if (n < 4) return 2;
    v += n - 4; /* cmd does not quote our own path, so a space in it looks like more arguments */
    if (!strpbrk(v[1], "/\\")) {
        snprintf(data, sizeof data, "%s/%s", PROJECTS, v[1]);
        v[1] = data;
    }
#ifdef _WIN32
    WSADATA w;
    _setmode(0, _O_BINARY);
    _setmode(1, _O_BINARY);
#else
    signal(SIGPIPE, SIG_IGN); /* if Synapse ends right now, send() says so and helper.py goes on */
#endif
    input = read_all(stdin, &size);
    if (!find(input, strcmp(v[2], "antigravity") ? "session_id" : "conversationId", session, sizeof session)) return slowly(v);
    snprintf(path, sizeof path, "%s/sessions/%s", v[1], session);
    if ((file = fopen(path, "rb"))) fclose(file);
    else if (strstr(input, "ynapse") || !strcmp(v[3], "SessionStart")) return slowly(v); /* perhaps it wants to join */
    else return 0;                                      /* not one of ours, so it is never slowed down */
    snprintf(path, sizeof path, "%s/address.json", v[1]);
    if (!(file = fopen(path, "rb"))) return slowly(v);
    where[fread(where, 1, sizeof where - 1, file)] = 0;
    fclose(file);
    text = strstr(where, "\"port\"");
    if (!text || sscanf(text + 6, " : %d", &port) != 1 || !find(where, "secret", secret, sizeof secret)) return slowly(v);
#ifdef _WIN32
    if (WSAStartup(0x202, &w)) return slowly(v);
#endif
    s = socket(AF_INET, SOCK_STREAM, 0);
    to.sin_family = AF_INET;
    to.sin_port = htons((unsigned short)port);
    to.sin_addr.s_addr = htonl(0x7f000001);
    if (connect(s, (struct sockaddr *)&to, sizeof to)) return slowly(v);
    snprintf(head, sizeof head, "hook %s %s %s %d %lu\n", secret, v[2], v[3], (int)getpid(), (unsigned long)size);
    if (send(s, head, (int)strlen(head), 0) < 0) return slowly(v);
    for (used = 0; used < size; used += (size_t)got)
        if ((got = send(s, input + used, (int)(size - used > 65536 ? 65536 : size - used), 0)) <= 0) return slowly(v);
    for (used = 0;; used += (size_t)got) {
        if (used + 65536 > room) reply = realloc(reply, (room += 131072) + 1);
        if (!reply) return 2;
        if ((got = recv(s, reply + used, 65536, 0)) <= 0) break;
    }
    closesocket(s);
    if (!used) return slowly(v);
    reply[used] = 0;
    /* "<length>\n<text>", so that an answer cut off by a crash is noticed */
    if (!(text = memchr(reply, '\n', used)) || sscanf(reply, "%zu", &wanted) != 1 || used - (size_t)(text + 1 - reply) != wanted) return slowly(v);
    fwrite(text + 1, 1, wanted, stdout);
    return 0;
}
