#version 440
// Nova's orb: liquid core, radial spectrum, HUD rings, orbiting arcs and particles.
// Output is premultiplied and transparent where nothing is drawn, so the orb can
// float over the desktop. Compile: ./face/build-shaders.sh

layout(location = 0) in vec2 qt_TexCoord0;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform buf {
    mat4 qt_Matrix;
    float qt_Opacity;
    float time;
    float level;    // 0..1 current audio level (mic or voice)
    float energy;   // overall liveliness
    float think;    // 0..1 thinking / working orbits
    float spectrum; // 0..1 how much the spectrum reacts
    float radius;   // orb core radius, in units of the item's smaller side
    float aspect;   // width / height
    float spin;     // accumulated particle rotation phase (integral of 1 + energy*5)
    vec4 tint;
    vec4 b0; vec4 b1; vec4 b2; vec4 b3; vec4 b4; vec4 b5; vec4 b6; vec4 b7;
};

const float PI = 3.14159265;
const float TAU = 6.28318531;

// float-only indexing: Qt may pick the GLSL ES 1.0 variant, which has no int ops
float pick(vec4 v, float j) { return j < 0.5 ? v.x : j < 1.5 ? v.y : j < 2.5 ? v.z : v.w; }
float band(float i) {
    i = clamp(floor(i), 0.0, 31.0);
    float q = floor(i / 4.0);
    vec4 v = q < 0.5 ? b0 : q < 1.5 ? b1 : q < 2.5 ? b2 : q < 3.5 ? b3
           : q < 4.5 ? b4 : q < 5.5 ? b5 : q < 6.5 ? b6 : b7;
    return pick(v, i - q * 4.0);
}
// smooth, wrapping lookup between neighbouring bands
float bandSmooth(float x) {
    x = mod(x, 32.0);
    float i = floor(x);
    return mix(band(i), band(mod(i + 1.0, 32.0)), smoothstep(0.0, 1.0, x - i));
}

float hash(vec2 p) { return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }

// anti-aliased line of half-width w (in r units) around distance d
float line(float d, float w, float px) { return 1.0 - smoothstep(w, w + px * 1.5, abs(d)); }

// angular window: is angle a inside [a0, a0 + len] (wrapping)?
float arcMask(float a, float a0, float len) {
    float d = mod(a - a0, TAU);
    return step(d, len);
}

void main() {
    // centered coords, in units of the smaller side, then in orb radii
    vec2 uv = qt_TexCoord0 - 0.5;
    if (aspect >= 1.0) uv.x *= aspect; else uv.y /= aspect;
    vec2 p = uv / radius;
    float r = length(p);
    float a = atan(p.y, p.x);
    float px = fwidth(r);
    float t = time;

    vec3 c = tint.rgb;
    float acc = 0.0;      // tinted light
    float white = 0.0;    // white-hot light

    // ---- glow around the core
    float glowR = 1.25 + level * 0.5;
    acc += exp(-r * r / (glowR * glowR) * 3.0) * (0.35 + energy * 0.5);

    // ---- liquid core: 6 layered deformed rings
    for (int L = 0; L < 6; L++) {
        float fl = float(L);
        float amp = (0.025 + energy * 0.22) * (1.0 - fl * 0.1);
        float base = 0.62 + fl * 0.075 + level * 0.12;
        float d = sin(a * 3.0 + t * (1.1 + fl * 0.3)) * 0.5
                + sin(a * 5.0 - t * (1.7 + fl * 0.2) + fl) * 0.3
                + sin(a * 8.0 + t * 2.3 + fl * 2.0) * 0.2;
        // mirrored angle so the ring closes without a seam
        float bx = abs(mod(a + PI * 0.5 + fl * 0.7, TAU) / TAU * 2.0 - 1.0) * 31.0;
        float rr = base * (1.0 + amp * d + bandSmooth(bx) * 0.12 * spectrum);
        float alpha = 0.18 + 0.5 * (1.0 - fl / 6.0) * (0.4 + energy);
        float first = 1.0 - step(0.5, fl);
        float w = mix(0.006, 0.012, first);
        acc += line(r - rr, w, px) * alpha;
        acc += first * exp(-abs(r - rr) * 40.0) * alpha * 0.35; // soft glow of main ring
    }

    // ---- white-hot center
    white += exp(-r * r * 14.0) * (0.25 + energy * 0.6);

    // ---- radial spectrum (96 bars, mirrored left/right)
    {
        float n = 96.0;
        float ang = mod(a + PI * 0.5, TAU);              // 0 at top
        float slot = ang / TAU * n;
        float idx = floor(slot);
        float mirrored = idx < n * 0.5 ? idx : n - 1.0 - idx;
        float v = band(mirrored / (n * 0.5) * 32.0) * mix(0.2, 1.0, spectrum);
        float r0 = 1.22, r1 = r0 + 0.03 + v * 0.75;
        float across = abs(fract(slot) - 0.5) * TAU / n * r;  // distance from bar center
        float bar = (1.0 - smoothstep(0.009, 0.009 + px * 1.5, across))
                  * smoothstep(r0 - px, r0 + px, r) * (1.0 - smoothstep(r1 - px, r1 + px, r));
        acc += bar * (0.25 + v * 0.7);
    }

    // ---- HUD rings with ticks
    {
        acc += line(r - 2.25, 0.002, px) * 0.10;
        float rot1 = t * 0.05;
        float tk = fract((a - rot1) / TAU * 120.0);
        float isLong = step(fract((a - rot1) / TAU * 20.0), 1.0 / 6.0 * 0.999);
        float tlen = mix(0.035, 0.07, isLong);
        acc += step(abs(tk - 0.5), 0.06) * step(2.25, r) * step(r, 2.25 + tlen) * mix(0.10, 0.22, isLong);

        acc += line(r - 1.95, 0.002, px) * 0.16;
        float rot2 = -t * 0.09;
        float tk2 = fract((a - rot2) / TAU * 72.0);
        acc += step(abs(tk2 - 0.5), 0.07) * step(1.95, r) * step(r, 1.99) * 0.2;

        // four rotating arcs
        float rot3 = t * 0.25;
        float arcs = arcMask(a, rot3, 0.5) + arcMask(a, rot3 + PI * 0.5, 0.5)
                   + arcMask(a, rot3 + PI, 0.5) + arcMask(a, rot3 + PI * 1.5, 0.5);
        acc += line(r - 2.08, 0.008, px) * arcs * 0.22;
    }

    // ---- thinking / working orbits
    if (think > 0.01) {
        for (int k = 0; k < 3; k++) {
            float fk = float(k);
            float dir = fk > 0.5 && fk < 1.5 ? -1.0 : 1.0;
            float a0 = t * (2.2 + fk * 0.7) * dir + fk * 2.1;
            float len = 1.1 + 0.4 * sin(t * 3.0 + fk);
            float rk = 1.32 + fk * 0.13;
            float m = arcMask(a, a0, len);
            acc += (line(r - rk, 0.012, px) * 0.7 + exp(-abs(r - rk) * 60.0) * 0.15) * m * think;
            vec2 head = vec2(cos(a0), sin(a0)) * rk;
            acc += exp(-length(p - head) * 90.0) * think * 1.2;
        }
    }

    // ---- particles: hashed dots on rotating rings
    {
        float rings = 18.0;
        float ri = floor((r - 1.1) / 1.6 * rings);
        if (ri >= 0.0 && ri < rings) {
            float sp = (hash(vec2(ri, 1.7)) - 0.5) * 0.25;
            float cells = 36.0 + ri * 2.0;
            float aa = mod(a + spin * sp + PI, TAU) / TAU * cells;
            vec2 cell = vec2(floor(aa), ri);
            float h = hash(cell);
            if (h > 0.68) {
                float ca = (floor(aa) + 0.5) / cells * TAU - spin * sp - PI;
                float cr = 1.1 + (ri + 0.5) / rings * 1.6 + 0.04 * sin(t * 0.7 + h * 10.0) + level * 0.25 * h;
                vec2 dp = vec2(cos(ca), sin(ca)) * cr;
                float d = length(p - dp);
                float size = (0.005 + h * 0.009);
                acc += (1.0 - smoothstep(size, size + px * 1.5, d)) * (0.15 + h * 0.5) * (0.5 + energy);
            }
        }
    }

    vec3 col = c * acc + vec3(white);
    float alpha = clamp(max(max(col.r, col.g), col.b), 0.0, 1.0);
    col = min(col, vec3(1.0));
    fragColor = vec4(col, alpha) * qt_Opacity;
}
