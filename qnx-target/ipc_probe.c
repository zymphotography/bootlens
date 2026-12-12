/*
 * ipc_probe.c - QNX native message-passing round-trip latency probe.
 *
 * A server thread creates a channel (ChannelCreate) and replies to
 * messages (MsgReceive/MsgReply); the main thread connects
 * (ConnectAttach) and times MsgSend round trips.  This measures the
 * synchronous IPC path that QNX resource managers (slogger2, io-sock,
 * devb-*, ...) are built on - the same readiness path BootLens models
 * on the host when it simulates waitfor.
 *
 * NOT YET TESTED ON A REAL SDP: this source was written on a host
 * without a QNX SDP licence.  After obtaining a licence and installing
 * QNX SDP 8.0, build with the supplied Makefile (qcc) and run on the
 * target, e.g.:  ./ipc_probe 10000
 */
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/neutrino.h>
#include <time.h>
#include <unistd.h>

#ifndef EOK
#define EOK 0 /* QNX errno.h defines this; guard for host syntax checks */
#endif

#define MSG_PING 0xB001
#define MSG_STOP 0xB002

struct probe_msg {
    uint16_t type;
    uint16_t reserved;
    uint32_t seq;
    uint32_t checksum;
};

struct probe_reply {
    uint32_t seq;
    uint32_t checksum;
};

static int g_chid = -1;

static uint32_t checksum_of(uint32_t seq)
{
    return seq * 2654435761u ^ 0x9E3779B9u;
}

static void *server_thread(void *arg)
{
    (void)arg;
    for (;;) {
        struct probe_msg msg;
        rcvid_t rcvid = MsgReceive(g_chid, &msg, sizeof(msg), NULL);
        if (rcvid == -1) {
            if (errno == EINTR)
                continue;
            perror("MsgReceive");
            return NULL;
        }
        if (rcvid == 0)
            continue; /* pulse: ignore */
        if (msg.type == MSG_STOP) {
            struct probe_reply reply = {msg.seq, msg.checksum};
            MsgReply(rcvid, EOK, &reply, sizeof(reply));
            return NULL;
        }
        struct probe_reply reply = {msg.seq, checksum_of(msg.seq)};
        if (MsgReply(rcvid, EOK, &reply, sizeof(reply)) == -1)
            perror("MsgReply");
    }
}

static double now_seconds(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

int main(int argc, char **argv)
{
    int iterations = (argc > 1) ? atoi(argv[1]) : 10000;
    if (iterations <= 0) {
        fprintf(stderr, "usage: %s [iterations]\n", argv[0]);
        return 2;
    }

    g_chid = ChannelCreate(0);
    if (g_chid == -1) {
        perror("ChannelCreate");
        return 1;
    }

    pthread_t server;
    if (pthread_create(&server, NULL, server_thread, NULL) != 0) {
        perror("pthread_create");
        ChannelDestroy(g_chid);
        return 1;
    }

    /* ND_LOCAL_NODE (0): connect to a channel in this process.
     * _NTO_SIDE_CHANNEL: allocate a side-channel connection index so
     * this connection does not collide with fd-based connections.
     * For a cross-process probe, publish the channel with
     * name_attach() instead and ConnectAttach() to the server's
     * pid/chid. */
    int coid = ConnectAttach(0, 0, g_chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) {
        perror("ConnectAttach");
        ChannelDestroy(g_chid);
        return 1;
    }

    double best = 1e30, worst = 0.0, total = 0.0;
    int completed = 0;
    for (int i = 0; i < iterations; i++) {
        struct probe_msg msg = {MSG_PING, 0, (uint32_t)i, checksum_of((uint32_t)i)};
        struct probe_reply reply;
        double t0 = now_seconds();
        int status = MsgSend(coid, &msg, sizeof(msg), &reply, sizeof(reply));
        double elapsed = now_seconds() - t0;
        if (status == -1) {
            perror("MsgSend");
            break;
        }
        if (reply.seq != (uint32_t)i || reply.checksum != checksum_of((uint32_t)i)) {
            fprintf(stderr, "reply mismatch at iteration %d\n", i);
            break;
        }
        completed++;
        total += elapsed;
        if (elapsed < best)
            best = elapsed;
        if (elapsed > worst)
            worst = elapsed;
    }

    struct probe_msg stop = {MSG_STOP, 0, 0, 0};
    struct probe_reply reply;
    if (MsgSend(coid, &stop, sizeof(stop), &reply, sizeof(reply)) == -1)
        perror("MsgSend (stop)");
    pthread_join(server, NULL);
    ConnectDetach(coid);
    ChannelDestroy(g_chid);

    if (completed != iterations) {
        /* A partial run has no meaningful avg/min/max: report the
         * failure only, never statistics over the wrong sample. */
        fprintf(stderr,
                "ipc_probe: FAILED after %d of %d round trips; "
                "no statistics reported\n", completed, iterations);
        return 1;
    }
    printf("ipc_probe: %d round trips, avg %.2f us, min %.2f us, max %.2f us\n",
           completed, total / completed * 1e6, best * 1e6, worst * 1e6);
    return 0;
}
