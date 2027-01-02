// SPDX-License-Identifier: GPL-3.0-or-later
package com.openn3display.field;

import android.media.Image;
import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaFormat;

import java.io.ByteArrayOutputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;

/**
 * Stock-firmware DJI LogicLink USB-Accessory (`com.dji.logiclink`) video & handshake engine.
 *
 * Adapted from the GPL-3.0 `350d/metastreamer` LogicLink/DUML protocol:
 * Allows 100 % unrooted STOCK DJI Goggles 2 (`ZV900`), DJI Goggles Integra (`ZV901`),
 * DJI Goggles 3 (`ZV902`), and stock DJI Goggles N3 (`ZV300`) to stream live H.264 video
 * over USB-C directly to the Android phone + `:8080` iPhone Safari Wi-Fi Hotspot!
 */
public final class LogicLinkAoaHelper {

    public static final int PORT_CONTROL = 0x5749;
    public static final int PORT_VIDEO_A = 0x574A;
    public static final int PORT_VIDEO_B = 0x574B;

    private static final int APP_ADDR = 0x02;
    private static final int TOPIC_HOST = 0x28;
    private static final int REGISTRAR = 0x3C;
    private static final int FLAGS_REQUEST = 0x40;
    private static final int FLAGS_RESPONSE = 0x80;
    private static final int CMD_GENERAL = 0x00;
    private static final int CMD_IDENTITY = 0x81;
    private static final int CMD_LINK = 0x88;
    private static final int CMD_TOPIC = 0x99;
    private static final int OP_HEARTBEAT = 0x19;
    private static final int OP_HEARTBEAT_ACK = 0x1A;

    public interface FrameCallback {
        void onDecodedJpeg(byte[] jpeg);
        void onStatus(String msg, String colorHex);
    }

    private final OutputStream usbOut;
    private final FrameCallback callback;
    private int seq = 1;
    private boolean announcedLive = false;

    private final ByteArrayOutputStream nalBuf = new ByteArrayOutputStream(262144);
    private MediaCodec codec;
    private byte[] sps;
    private byte[] pps;
    private long ptsUs = 0;
    private long lastJpegMs = 0;
    private final MediaCodec.BufferInfo bufInfo = new MediaCodec.BufferInfo();

    public LogicLinkAoaHelper(OutputStream usbOut, FrameCallback callback) {
        this.usbOut = usbOut;
        this.callback = callback;
    }

    /** Send the 3 DJI Fly / LogicLink registration packets once after opening UsbAccessory. */
    public void sendRegistration() {
        if (usbOut == null) return;
        try {
            byte[] topic = new byte[13 + 2 + 13 + 4];
            byte[] prefix = new byte[]{0x02, 0x02, 0x00, 0x00, (byte) 0xD5, 0x07, 0x00, 0x00, 0x00, 0x00, 0x00, 0x13, 0x00};
            System.arraycopy(prefix, 0, topic, 0, prefix.length);
            topic[13] = 13;
            topic[14] = 0;
            byte[] name = "camcap_common".getBytes("US-ASCII");
            System.arraycopy(name, 0, topic, 15, 13);
            request(TOPIC_HOST, CMD_TOPIC, topic);

            byte[] reg = new byte[]{0x17, 0x00, 0x00, 0x23, 0x00, 'A', 'P', 'P', 0, 0, 0, 0, 0, 0x02};
            request(REGISTRAR, CMD_LINK, reg);

            byte[] verStr = "1.21.1".getBytes("US-ASCII");
            byte[] ver = new byte[8 + 2 + verStr.length];
            ver[0] = 0x1D;
            ver[2] = 0x01;
            ver[7] = 0x01;
            ver[8] = (byte) (verStr.length + 1);
            System.arraycopy(verStr, 0, ver, 10, verStr.length);
            request(REGISTRAR, CMD_LINK, ver);
        } catch (Exception ignored) {
        }
    }

    /**
     * Try to parse one `0x55 0xCC` LogicLink packet at `buf[pos .. rxLen)`.
     *
     * @return Total consumed bytes (> 0) if a complete LogicLink packet was handled,
     *         0 if `buf[pos..]` is an incomplete LogicLink packet (caller should wait for more USB bytes),
     *         or -1 if `buf[pos]` is NOT a valid LogicLink header.
     */
    public int tryConsumePacket(byte[] buf, int pos, int rxLen) {
        if (pos + 8 > rxLen) return -1;
        if ((buf[pos] & 0xFF) != 0x55 || (buf[pos + 1] & 0xFF) != 0xCC) return -1;
        int port = (buf[pos + 2] & 0xFF) | ((buf[pos + 3] & 0xFF) << 8);
        if (port != PORT_CONTROL && port != PORT_VIDEO_A && port != PORT_VIDEO_B) {
            return -1;
        }
        int ilen = (buf[pos + 4] & 0xFF) | ((buf[pos + 5] & 0xFF) << 8);
        if (ilen < 0 || ilen > 65535) return -1;
        int total = 8 + ilen;
        if (pos + total > rxLen) {
            return 0; // wait for more bytes
        }

        int inOff = pos + 8;
        if (port == PORT_VIDEO_A || port == PORT_VIDEO_B) {
            if (ilen >= 13 && (buf[inOff] & 0xFF) == 0x55) {
                int dl = (buf[inOff + 1] & 0xFF) | (((buf[inOff + 2] & 0x03)) << 8);
                if (dl == ilen) {
                    if (ilen > 13) onVideoBytes(buf, inOff + 11, ilen - 13);
                } else {
                    onVideoBytes(buf, inOff, ilen);
                }
            } else if (ilen > 0) {
                onVideoBytes(buf, inOff, ilen);
            }
        } else if (ilen >= 13 && (buf[inOff] & 0xFF) == 0x55) {
            int dl = (buf[inOff + 1] & 0xFF) | (((buf[inOff + 2] & 0x03)) << 8);
            if (dl == ilen && crc8(buf, inOff, 3) == (buf[inOff + 3] & 0xFF)) {
                onDuml(buf, inOff, ilen);
            }
        }
        return total;
    }

    public void close() {
        if (codec != null) {
            try { codec.stop(); } catch (Exception ignored) {}
            try { codec.release(); } catch (Exception ignored) {}
            codec = null;
        }
        nalBuf.reset();
    }

    private void onDuml(byte[] buf, int off, int len) {
        int src = buf[off + 4] & 0xFF;
        int flags = buf[off + 8] & 0xFF;
        int cmdSet = buf[off + 9] & 0xFF;
        int cmdId = buf[off + 10] & 0xFF;
        int s = (buf[off + 6] & 0xFF) | ((buf[off + 7] & 0xFF) << 8);
        int plOff = off + 11;
        int plen = len - 13;
        boolean isResp = (flags & 0x80) != 0;
        boolean wants = !isResp && (((flags >> 5) & 0x03) != 0);

        if (src == 2 || src == 5) return;
        if (cmdSet != CMD_GENERAL) {
            if (wants) sendDuml(src, s, FLAGS_RESPONSE, cmdSet, cmdId, new byte[]{0});
            return;
        }
        if (isResp || !wants) return;

        if (cmdId == CMD_IDENTITY) {
            byte[] r = new byte[1 + 32 + 8 + 8];
            r[1] = 'A';
            r[2] = 'P';
            r[3] = 'P';
            r[34] = 0x02;
            if (plen >= 48) {
                System.arraycopy(buf, plOff + 40, r, 41, 8);
            } else {
                r[41] = 0x05;
                r[42] = 0x1C;
            }
            sendDuml(src, s, FLAGS_RESPONSE, cmdSet, cmdId, r);
        } else if (cmdId == CMD_LINK && plen >= 1 && (buf[plOff] & 0xFF) == OP_HEARTBEAT) {
            sendDuml(src, s, FLAGS_RESPONSE, cmdSet, cmdId, new byte[]{OP_HEARTBEAT_ACK, 0, 0, 0, 0});
        } else {
            sendDuml(src, s, FLAGS_RESPONSE, cmdSet, cmdId, new byte[]{0});
        }
    }

    private void request(int dst, int cmdId, byte[] payload) {
        int s = (seq++) & 0xFFFF;
        sendDuml(dst, s, FLAGS_REQUEST, CMD_GENERAL, cmdId, payload);
    }

    private synchronized void sendDuml(int dst, int s, int flags, int cmdSet, int cmdId, byte[] payload) {
        if (usbOut == null) return;
        int plen = payload != null ? payload.length : 0;
        int dumlLen = 11 + plen + 2;
        byte[] out = new byte[8 + dumlLen];
        out[0] = 0x55;
        out[1] = (byte) 0xCC;
        out[2] = 0x49;
        out[3] = 0x57;
        out[4] = (byte) (dumlLen & 0xFF);
        out[5] = (byte) ((dumlLen >> 8) & 0xFF);
        out[6] = 0;
        out[7] = 0;
        int st = 8;
        out[st] = 0x55;
        out[st + 1] = (byte) (dumlLen & 0xFF);
        out[st + 2] = (byte) (((dumlLen >> 8) & 0x03) | (1 << 2));
        out[st + 3] = (byte) crc8(out, st, 3);
        out[st + 4] = (byte) APP_ADDR;
        out[st + 5] = (byte) dst;
        out[st + 6] = (byte) (s & 0xFF);
        out[st + 7] = (byte) ((s >> 8) & 0xFF);
        out[st + 8] = (byte) flags;
        out[st + 9] = (byte) cmdSet;
        out[st + 10] = (byte) cmdId;
        if (plen > 0) {
            System.arraycopy(payload, 0, out, st + 11, plen);
        }
        int c = crc16(out, st, 11 + plen);
        out[st + 11 + plen] = (byte) (c & 0xFF);
        out[st + 12 + plen] = (byte) ((c >> 8) & 0xFF);
        try {
            usbOut.write(out);
            usbOut.flush();
        } catch (Exception ignored) {
        }
    }

    private void onVideoBytes(byte[] data, int off, int len) {
        nalBuf.write(data, off, len);
        byte[] stream = nalBuf.toByteArray();
        int first = IntegraUsbStreamer.findAnnexBStartCode(stream, 0, stream.length);
        if (first < 0) {
            if (stream.length > 512 * 1024) nalBuf.reset();
            return;
        }
        int cur = first;
        while (true) {
            int next = IntegraUsbStreamer.findAnnexBStartCode(stream, cur + 4, stream.length);
            if (next < 0) break;
            int nalLen = next - cur;
            if (nalLen > 5) {
                int hdrOff = (stream[cur + 2] == 1) ? (cur + 3) : (cur + 4);
                int nalType = stream[hdrOff] & 0x1F;
                if (nalType == 7) {
                    sps = new byte[nalLen];
                    System.arraycopy(stream, cur, sps, 0, nalLen);
                } else if (nalType == 8) {
                    pps = new byte[nalLen];
                    System.arraycopy(stream, cur, pps, 0, nalLen);
                }
                if (codec == null && sps != null && pps != null) {
                    codec = createDecoder(sps, pps);
                    if (codec != null && !announcedLive && callback != null) {
                        announcedLive = true;
                        callback.onStatus("LIVE DJI Stock Goggles (LogicLink H.264)", "#4CC38A");
                    }
                }
                if (codec != null && (nalType == 1 || nalType == 5 || nalType == 7 || nalType == 8)) {
                    try {
                        int inIdx = codec.dequeueInputBuffer(8_000);
                        if (inIdx >= 0) {
                            ByteBuffer inBuf = codec.getInputBuffer(inIdx);
                            if (inBuf != null && inBuf.capacity() >= nalLen) {
                                inBuf.clear();
                                inBuf.put(stream, cur, nalLen);
                                int fl = (nalType == 7 || nalType == 8) ? MediaCodec.BUFFER_FLAG_CODEC_CONFIG : 0;
                                codec.queueInputBuffer(inIdx, 0, nalLen, ptsUs, fl);
                                ptsUs += 16_667;
                            }
                        }
                        int outIdx;
                        while ((outIdx = codec.dequeueOutputBuffer(bufInfo, 0)) >= 0) {
                            long now = System.currentTimeMillis();
                            if (now - lastJpegMs >= 32) {
                                Image img = null;
                                try {
                                    img = codec.getOutputImage(outIdx);
                                    if (img != null) {
                                        byte[] jpg = IntegraUsbStreamer.encodeYuv420ImageToJpeg(img, 82);
                                        if (jpg != null && jpg.length > 100 && callback != null) {
                                            lastJpegMs = now;
                                            callback.onDecodedJpeg(jpg);
                                        }
                                    }
                                } catch (Exception ignored) {
                                } finally {
                                    if (img != null) {
                                        try { img.close(); } catch (Exception ignored2) {}
                                    }
                                }
                            }
                            codec.releaseOutputBuffer(outIdx, false);
                        }
                    } catch (Exception ignored) {
                    }
                }
            }
            cur = next;
        }
        nalBuf.reset();
        if (cur < stream.length && (stream.length - cur) < 512 * 1024) {
            nalBuf.write(stream, cur, stream.length - cur);
        }
    }

    private static MediaCodec createDecoder(byte[] sps, byte[] pps) {
        try {
            MediaCodec c = MediaCodec.createDecoderByType("video/avc");
            MediaFormat fmt = MediaFormat.createVideoFormat("video/avc", 1920, 1080);
            fmt.setByteBuffer("csd-0", ByteBuffer.wrap(sps));
            fmt.setByteBuffer("csd-1", ByteBuffer.wrap(pps));
            fmt.setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible);
            c.configure(fmt, null, null, 0);
            c.start();
            return c;
        } catch (Exception e) {
            return null;
        }
    }

    public static int crc8(byte[] d, int off, int n) {
        int c = 0x77;
        for (int i = 0; i < n; i++) {
            c ^= (d[off + i] & 0xFF);
            for (int k = 0; k < 8; k++) {
                c = ((c & 1) != 0) ? ((c >> 1) ^ 0x8C) : (c >> 1);
            }
        }
        return c & 0xFF;
    }

    public static int crc16(byte[] d, int off, int n) {
        int c = 0x3692;
        for (int i = 0; i < n; i++) {
            c ^= (d[off + i] & 0xFF);
            for (int k = 0; k < 8; k++) {
                c = ((c & 1) != 0) ? ((c >> 1) ^ 0x8408) : (c >> 1);
            }
        }
        return c & 0xFFFF;
    }
}
