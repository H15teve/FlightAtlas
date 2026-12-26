#ifdef FLIGHTATLAS_PORTRAIT
#define FRAME_W 2160
#define FRAME_H 3840
#else
#define FRAME_W 3840
#define FRAME_H 2160
#endif
#define STR_IMPL(x) #x
#define STR(x) STR_IMPL(x)

#if defined(_WIN32) && defined(FLIGHTATLAS_D3D11)
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <dxgi1_2.h>
#endif

#include <cmath>
#include <cstdint>
#include <thread>
#include <vector>
#include <algorithm>
#include <cstring>
#include <string>
using namespace std;
#ifdef _WIN32
#define EXPORT extern "C" __declspec(dllexport)
#else
#define EXPORT extern "C"
#endif

#if defined(_WIN32) && defined(FLIGHTATLAS_D3D11)

namespace {
constexpr UINT kOutW = FRAME_W;
constexpr UINT kOutH = FRAME_H;
constexpr UINT kOutBytes = kOutW * kOutH * 3;
constexpr UINT kDayW = 5400;
constexpr UINT kDayH = 2700;
constexpr UINT kNightW = 13500;
constexpr UINT kNightH = 6750;

const char* kGlobeHLSL = R"HLSL(
cbuffer CamCB : register(b0) {
    float4 c0; // cx, cy, r, right.x
    float4 c1; // right.y, right.z, up.x, up.y
    float4 c2; // up.z, front.x, front.y, front.z
    float4 c3; // light.x, light.y, light.z, follow grade
    float4 c4; // x: Pacific opening fade, y: daylight reduction
};

Texture2D<float4> dayTex : register(t0);
Texture2D<float4> nightTex : register(t1);
SamplerState linClamp : register(s0);
RWByteAddressBuffer outBuf : register(u0);

float smooth01(float t) {
    t = clamp(t, 0.0f, 1.0f);
    return t * t * (3.0f - 2.0f * t);
}

float illumination(float mu) {
    return 0.009f + smooth01((mu + 0.125f) / 0.345f) * (0.48f + 0.51f * smooth01(mu));
}

float noiseKey(float2 p) {
    float3 h=frac(float3(p.x,p.y,p.x)*float3(.1031,.1030,.0973));
    h+=dot(h,h.yzx+33.33);
    return frac((h.x+h.y)*h.z);
}
float cloud(float2 p) {
    float2 a=floor(p), b=frac(p);
    b=b*b*(3.0-2.0*b);
    return lerp(lerp(noiseKey(a),noiseKey(a+float2(1,0)),b.x),
                lerp(noiseKey(a+float2(0,1)),noiseKey(a+1.0),b.x),b.y);
}
float3 starsAt(float2 pixel,float spacing,float gain,float chance) {
    float2 cell=floor(pixel/spacing);
    float seed=noiseKey(cell+spacing);
    float2 delta=pixel-spacing*(cell+.14+.72*float2(noiseKey(cell+3),noiseKey(cell+21)));
    float rr=dot(delta,delta);
    float lum=seed/chance;
    float sigma=.36+gain*.56*lum*lum;
    float bright=exp(-rr/(sigma*sigma))*gain*(80+160*lum);
    if (gain>1.1) bright+=gain*lum*(36*exp(-rr/9)+8*exp(-rr/46));
    return seed<chance ? bright*lerp(float3(.56,.78,1),float3(1,.91,.75),noiseKey(cell+8)) : 0;
}
float3 skyAt(float2 p) {
    float2 n=p*.004;
    float f=.45*cloud(n)+.29*cloud(n*2.6)+.16*cloud(n*6.6)+.10*cloud(n*21);
    float d=(p.x+.54*p.y-580)/190+(f-.5)*2;
    float milk=exp(-d*d)*f*f;
    float3 col=float3(2,5,14)+float3(8,10,20)*f*f+float3(42,48,92)*milk;
    col+=starsAt(p,10,.67,.43)+starsAt(p+31,23,1.02,.54)+starsAt(p+101,54,1.56,.48);
    return col;
}

uint3 shadePixel(uint i, uint j) {
    float cx = c0.x, cy = c0.y, r = c0.z;
    float3 rightV = float3(c0.w, c1.x, c1.y);
    float3 upV = float3(c1.z, c1.w, c2.x);
    float3 frontV = float3(c2.y, c2.z, c2.w);
    float3 lightV = float3(c3.x, c3.y, c3.z);
    float sx = dot(rightV, lightV);
    float sy = dot(upV, lightV);
    float thickness = lerp(clamp(r * 0.006f, 1.6f, 5.2f),clamp(r * 0.008f, 1.6f, 8.6f),c4.x);

    float fi = float(i) / 3.0f;
    float fj = float(j) / 3.0f;
    float x = (fi - cx) / r;
    float y = (cy - fj) / r;
    float q = 1.0f - x * x - y * y;
    float shade = FRAME_H > FRAME_W ? 0.9f : 1.0f - 0.67f * max(0.0f, (fj - 525.0f) / 195.0f)
                       - 0.57f * max(0.0f, (390.0f - fi) / 390.0f) * max(0.0f, (235.0f - fj) / 235.0f);

    if (q <= 0.0f) {
        float air = 0.0f;
        if (q * r > -22.0f * thickness) {
            float radius = sqrt(1.0f - q);
            float d = r * (radius - 1.0f) / thickness;
            air = max((0.24 - .12*c4.x) * c3.w, illumination((x * sx + y * sy) / radius)) * (0.78f * exp(-d) + 0.22f * exp(-0.42f * d));
        }
        // The sky is fixed in screen coordinates. Only the rim changes after the intro.
        float3 rim = lerp(float3(65,118,181),float3(94,149,209),c4.x);
        return (uint3)clamp(0.78 * skyAt(float2(fi,fj)) + shade*air*rim, 0., 255.);
    }

    float z = sqrt(q);
    float3 v = x * rightV + y * upV + z * frontV;
    float u = 6750.0f + 2148.59173f * atan2(v.y, v.x);
    float t = 3375.0f - 2148.59173f * asin(clamp(v.z, -1.0f, 1.0f));
    float2 nightUV = float2((clamp(u, 0.0f, 13499.0f) + 0.5f) / 13500.0f,
                            (clamp(t, 0.0f, 6749.0f) + 0.5f) / 6750.0f);
    float3 nightSample = nightTex.SampleLevel(linClamp, nightUV, 0).rgb * 255.0f;

    float mu = dot(v, lightV);
    float direct = 0.5f * (mu + sqrt(mu * mu + 0.0025f));
    float sky = smooth01((mu + 0.24f) / 0.52f);
    float sunVal = 0.79f * sqrt(direct) + 0.39f * sky;
    float lights = 1.0f - smooth01((mu + 0.21f) / 0.26f);
    float dusk = 1.0f - smooth01((mu + 0.10f) / 0.42f);

    float2 dayUV = float2((clamp(u * 0.4f, 0.0f, 5399.0f) + 0.5f) / 5400.0f,
                          (clamp(t * 0.4f, 0.0f, 2699.0f) + 0.5f) / 2700.0f);
    float3 daySample = dayTex.SampleLevel(linClamp, dayUV, 0).rgb * 255.0f;

    float3 daylight = sunVal * (daySample * 1.26f + float3(14.0f, 37.0f, 55.0f));
    daylight *= (1.0f - dusk * float3(0.24f, 0.10f, 0.0f));
    float3 nightC = nightSample * lights;
    float lum = dot(daylight, float3(0.22, 0.70, 0.08));
    daylight = lerp(daylight, lum * float3(0.72, 0.90, 1.08), 0.38 * c3.w) * (1.0 - 0.24 * c3.w);
    nightC *= 1.0 + 0.16 * c3.w;
    daylight *= lerp(float3(1,1,1),float3(.68,.90,.82),c4.x);
    // Fade in above the horizon only. Preserve diffuse twilight on the night side.
    daylight *= 1.0f - c4.y * smooth01(mu / 0.24f);
    float3 rgb = sqrt(nightC * nightC + daylight * daylight);

    float introDim = c4.x * (1.0 - smooth01((mu + .2) / .58));
    rgb *= lerp(float3(1,1,1),float3(.48,.52,.57),introDim);
    float fog = pow(max(0.0f, 1.0f - z), 4.0f);
    float edge = exp(-q * r / (3.5f * thickness));
    float scatter = max((0.24 - .12*c4.x) * c3.w, illumination(mu));
    float haze = scatter * (0.61f * fog + 0.39f * edge);
    float surface = (0.78f - 0.50f * fog) * (1.0f - edge);

    uint r8 = (uint)min(255.0f, max(0.0f, shade * (6.0f - 2*introDim + rgb.r * surface + 65.0f * haze)));
    uint g8 = (uint)min(255.0f, max(0.0f, shade * (14.0f - 9*introDim - 5.0f * edge + rgb.g * surface + 118.0f * haze)));
    uint b8 = (uint)min(255.0f, max(0.0f, shade * (25.0f - 14*introDim - 7.0f * edge + rgb.b * surface + 181.0f * haze)));
    return uint3(r8, g8, b8);
}

[numthreads(16, 16, 1)]
void CSMain(uint3 dtid : SV_DispatchThreadID) {
    uint gx = dtid.x;
    uint j = dtid.y;
    if (gx >= FRAME_W / 4 || j >= FRAME_H) return;
    uint i0 = gx * 4u;
    uint3 p0 = shadePixel(i0, j);
    uint3 p1 = shadePixel(i0 + 1u, j);
    uint3 p2 = shadePixel(i0 + 2u, j);
    uint3 p3 = shadePixel(i0 + 3u, j);
    uint w0 = p0.r | (p0.g << 8) | (p0.b << 16) | (p1.r << 24);
    uint w1 = p1.g | (p1.b << 8) | (p2.r << 16) | (p2.g << 24);
    uint w2 = p2.b | (p3.r << 8) | (p3.g << 16) | (p3.b << 24);
    uint byteOff = (j * FRAME_W + i0) * 3u;
    outBuf.Store3(byteOff, uint3(w0, w1, w2));
}
)HLSL";

struct GpuState {
    ID3D11Device* dev = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    ID3D11ComputeShader* cs = nullptr;
    ID3D11Buffer* cb = nullptr;
    ID3D11Texture2D* dayTex = nullptr;
    ID3D11Texture2D* nightTex = nullptr;
    ID3D11ShaderResourceView* daySRV = nullptr;
    ID3D11ShaderResourceView* nightSRV = nullptr;
    ID3D11SamplerState* sampler = nullptr;
    ID3D11Buffer* outBuf = nullptr;
    ID3D11UnorderedAccessView* outUAV = nullptr;
    ID3D11Buffer* staging = nullptr;
    string name;
    bool ready = false;
};

GpuState g_gpu;

template <typename T>
void safe_release(T*& p) {
    if (p) { p->Release(); p = nullptr; }
}

void cleanup_gpu() {
    safe_release(g_gpu.staging);
    safe_release(g_gpu.outUAV);
    safe_release(g_gpu.outBuf);
    safe_release(g_gpu.sampler);
    safe_release(g_gpu.nightSRV);
    safe_release(g_gpu.daySRV);
    safe_release(g_gpu.nightTex);
    safe_release(g_gpu.dayTex);
    safe_release(g_gpu.cb);
    safe_release(g_gpu.cs);
    safe_release(g_gpu.ctx);
    safe_release(g_gpu.dev);
    g_gpu.name.clear();
    g_gpu.ready = false;
}

bool create_rgba_texture(ID3D11Device* dev, const unsigned char* rgb, UINT w, UINT h,
                         ID3D11Texture2D** outTex, ID3D11ShaderResourceView** outSRV) {
    size_t count = size_t(w) * size_t(h);
    vector<unsigned char> rgba(count * 4);
    for (size_t idx = 0; idx < count; ++idx) {
        rgba[idx * 4 + 0] = rgb[idx * 3 + 0];
        rgba[idx * 4 + 1] = rgb[idx * 3 + 1];
        rgba[idx * 4 + 2] = rgb[idx * 3 + 2];
        rgba[idx * 4 + 3] = 255;
    }
    D3D11_TEXTURE2D_DESC td{};
    td.Width = w;
    td.Height = h;
    td.MipLevels = 1;
    td.ArraySize = 1;
    td.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    td.SampleDesc.Count = 1;
    td.Usage = D3D11_USAGE_IMMUTABLE;
    td.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    D3D11_SUBRESOURCE_DATA init{};
    init.pSysMem = rgba.data();
    init.SysMemPitch = w * 4;
    if (FAILED(dev->CreateTexture2D(&td, &init, outTex))) return false;
    D3D11_SHADER_RESOURCE_VIEW_DESC sd{};
    sd.Format = td.Format;
    sd.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
    sd.Texture2D.MipLevels = 1;
    return SUCCEEDED(dev->CreateShaderResourceView(*outTex, &sd, outSRV));
}

string wide_to_utf8(const WCHAR* ws) {
    if (!ws) return {};
    int len = WideCharToMultiByte(CP_UTF8, 0, ws, -1, nullptr, 0, nullptr, nullptr);
    if (len <= 1) return {};
    string out(len - 1, '\0');
    WideCharToMultiByte(CP_UTF8, 0, ws, -1, out.data(), len, nullptr, nullptr);
    return out;
}
} // namespace

EXPORT void gpu_release() {
    cleanup_gpu();
}

EXPORT int gpu_name(char* out, int cap) {
    if (!out || cap <= 0 || !g_gpu.ready) return 0;
    size_t n = min(size_t(cap - 1), g_gpu.name.size());
    memcpy(out, g_gpu.name.data(), n);
    out[n] = '\0';
    return int(n);
}

EXPORT int gpu_init(const unsigned char* day, const unsigned char* tex) {
    cleanup_gpu();
    if (!day || !tex) return 0;
    IDXGIFactory1* factory = nullptr;
    IDXGIAdapter1* bestAdapter = nullptr;
    SIZE_T bestVram = 0;
    string bestName;
    if (SUCCEEDED(CreateDXGIFactory1(__uuidof(IDXGIFactory1), (void**)&factory))) {
        for (UINT i = 0;; ++i) {
            IDXGIAdapter1* adapter = nullptr;
            if (factory->EnumAdapters1(i, &adapter) == DXGI_ERROR_NOT_FOUND) break;
            DXGI_ADAPTER_DESC1 desc{};
            if (SUCCEEDED(adapter->GetDesc1(&desc)) && !(desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE)) {
                if (!bestAdapter || desc.DedicatedVideoMemory > bestVram) {
                    safe_release(bestAdapter);
                    bestAdapter = adapter;
                    bestVram = desc.DedicatedVideoMemory;
                    bestName = wide_to_utf8(desc.Description);
                    continue;
                }
            }
            adapter->Release();
        }
        factory->Release();
    }

    D3D_FEATURE_LEVEL levels[] = { D3D_FEATURE_LEVEL_11_0 };
    D3D_FEATURE_LEVEL obtained = D3D_FEATURE_LEVEL_11_0;
    D3D_DRIVER_TYPE dtype = bestAdapter ? D3D_DRIVER_TYPE_UNKNOWN : D3D_DRIVER_TYPE_HARDWARE;
    HRESULT hr = D3D11CreateDevice(bestAdapter, dtype, nullptr, 0, levels, 1, D3D11_SDK_VERSION,
                                   &g_gpu.dev, &obtained, &g_gpu.ctx);
    safe_release(bestAdapter);
    if (FAILED(hr) || !g_gpu.dev || !g_gpu.ctx) {
        cleanup_gpu();
        return 0;
    }

    ID3DBlob* blob = nullptr;
    ID3DBlob* err = nullptr;
    const D3D_SHADER_MACRO dims[] = {{"FRAME_W", STR(FRAME_W)}, {"FRAME_H", STR(FRAME_H)}, {nullptr, nullptr}};
    hr = D3DCompile(kGlobeHLSL, strlen(kGlobeHLSL), "globe_cs", dims, nullptr, "CSMain",
                    "cs_5_0", D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &blob, &err);
    safe_release(err);
    if (FAILED(hr) || !blob) {
        safe_release(blob);
        cleanup_gpu();
        return 0;
    }
    hr = g_gpu.dev->CreateComputeShader(blob->GetBufferPointer(), blob->GetBufferSize(), nullptr, &g_gpu.cs);
    safe_release(blob);
    if (FAILED(hr)) {
        cleanup_gpu();
        return 0;
    }

    if (!create_rgba_texture(g_gpu.dev, day, kDayW, kDayH, &g_gpu.dayTex, &g_gpu.daySRV) ||
        !create_rgba_texture(g_gpu.dev, tex, kNightW, kNightH, &g_gpu.nightTex, &g_gpu.nightSRV)) {
        cleanup_gpu();
        return 0;
    }

    D3D11_SAMPLER_DESC sd{};
    sd.Filter = D3D11_FILTER_MIN_MAG_LINEAR_MIP_POINT;
    sd.AddressU = D3D11_TEXTURE_ADDRESS_WRAP;
    sd.AddressV = D3D11_TEXTURE_ADDRESS_CLAMP;
    sd.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    sd.MaxLOD = D3D11_FLOAT32_MAX;
    if (FAILED(g_gpu.dev->CreateSamplerState(&sd, &g_gpu.sampler))) {
        cleanup_gpu();
        return 0;
    }

    D3D11_BUFFER_DESC cbd{};
    cbd.ByteWidth = 80;
    cbd.Usage = D3D11_USAGE_DYNAMIC;
    cbd.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    cbd.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    if (FAILED(g_gpu.dev->CreateBuffer(&cbd, nullptr, &g_gpu.cb))) {
        cleanup_gpu();
        return 0;
    }

    D3D11_BUFFER_DESC obd{};
    obd.ByteWidth = kOutBytes;
    obd.Usage = D3D11_USAGE_DEFAULT;
    obd.BindFlags = D3D11_BIND_UNORDERED_ACCESS;
    obd.MiscFlags = D3D11_RESOURCE_MISC_BUFFER_ALLOW_RAW_VIEWS;
    if (FAILED(g_gpu.dev->CreateBuffer(&obd, nullptr, &g_gpu.outBuf))) {
        cleanup_gpu();
        return 0;
    }

    D3D11_UNORDERED_ACCESS_VIEW_DESC uvd{};
    uvd.Format = DXGI_FORMAT_R32_TYPELESS;
    uvd.ViewDimension = D3D11_UAV_DIMENSION_BUFFER;
    uvd.Buffer.NumElements = kOutBytes / 4;
    uvd.Buffer.Flags = D3D11_BUFFER_UAV_FLAG_RAW;
    if (FAILED(g_gpu.dev->CreateUnorderedAccessView(g_gpu.outBuf, &uvd, &g_gpu.outUAV))) {
        cleanup_gpu();
        return 0;
    }

    D3D11_BUFFER_DESC sbd{};
    sbd.ByteWidth = kOutBytes;
    sbd.Usage = D3D11_USAGE_STAGING;
    sbd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    if (FAILED(g_gpu.dev->CreateBuffer(&sbd, nullptr, &g_gpu.staging))) {
        cleanup_gpu();
        return 0;
    }

    g_gpu.name = bestName.empty() ? "D3D11 GPU" : bestName;
    g_gpu.ready = true;
    return 1;
}

EXPORT int gpu_render(unsigned char* out, const double* cam) {
    if (!g_gpu.ready || !out || !cam) return 0;
    D3D11_MAPPED_SUBRESOURCE mapped{};
    if (FAILED(g_gpu.ctx->Map(g_gpu.cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &mapped))) return 0;
    float* cbData = reinterpret_cast<float*>(mapped.pData);
    for (int i = 0; i < 15; ++i) cbData[i] = float(cam[i]);
    cbData[15] = float(cam[15]);
    cbData[16] = float(cam[16]);
    cbData[17] = float(cam[17]);
    g_gpu.ctx->Unmap(g_gpu.cb, 0);

    ID3D11ShaderResourceView* srvs[2] = { g_gpu.daySRV, g_gpu.nightSRV };
    g_gpu.ctx->CSSetShader(g_gpu.cs, nullptr, 0);
    g_gpu.ctx->CSSetConstantBuffers(0, 1, &g_gpu.cb);
    g_gpu.ctx->CSSetShaderResources(0, 2, srvs);
    g_gpu.ctx->CSSetSamplers(0, 1, &g_gpu.sampler);
    g_gpu.ctx->CSSetUnorderedAccessViews(0, 1, &g_gpu.outUAV, nullptr);
    g_gpu.ctx->Dispatch((kOutW + 63) / 64, (kOutH + 15) / 16, 1);

    ID3D11UnorderedAccessView* nullUAV = nullptr;
    g_gpu.ctx->CSSetUnorderedAccessViews(0, 1, &nullUAV, nullptr);
    g_gpu.ctx->CopyResource(g_gpu.staging, g_gpu.outBuf);

    if (FAILED(g_gpu.ctx->Map(g_gpu.staging, 0, D3D11_MAP_READ, 0, &mapped))) return 0;
    memcpy(out, mapped.pData, kOutBytes);
    g_gpu.ctx->Unmap(g_gpu.staging, 0);
    return 1;
}
#else
EXPORT int gpu_init(const unsigned char*, const unsigned char*) { return 0; }
EXPORT int gpu_render(unsigned char*, const double*) { return 0; }
EXPORT void gpu_release() {}
EXPORT int gpu_name(char*, int) { return 0; }
#endif

// CPU fallback for the persistent sky. Pixel coordinates keep the stars fixed as the globe turns.
static float starNoise(int x,int y){
 unsigned h=unsigned(x)*374761393u+unsigned(y)*668265263u;
 h=(h^(h>>13))*1274126177u;
 return float(h^(h>>16))/4294967296.f;
}
static float skyLayer(float x,float y,float spacing,float gain,float chance){
 int i=int(x/spacing),j=int(y/spacing);
 float seed=starNoise(i+int(spacing),j+int(spacing));
 if(seed>=chance)return 0;
 float dx=x-spacing*(i+.14f+.72f*starNoise(i+3,j+3));
 float dy=y-spacing*(j+.14f+.72f*starNoise(i+21,j+21));
 float rr=dx*dx+dy*dy,lum=seed/chance,sigma=.36f+gain*.56f*lum*lum;
 float val=expf(-rr/(sigma*sigma))*gain*(80+160*lum);
 return gain>1.1f?val+gain*lum*(36*expf(-rr/9)+8*expf(-rr/46)):val;
}

// Native landscape or portrait RGB output. Python keeps the two contiguous image buffers alive.
EXPORT void render(unsigned char*out,double*cam,const unsigned char*day,const unsigned char*tex){
 float cx=cam[0],cy=cam[1],r=cam[2],grade=cam[15],opening=cam[16];
 // Project the same solar vector used for terrain into the camera plane.
 auto proj=[&](int k){return float(cam[k]*cam[12]+cam[k+1]*cam[13]+cam[k+2]*cam[14]);};
 const float sx=proj(3),sy=proj(6);
 auto smooth=[](float t){t=clamp(t,0.f,1.f);return t*t*(3.f-2.f*t);};
 auto illumination=[&](float mu){
  return .009f+smooth((mu+.125f)/.345f)*(.48f+.51f*smooth(mu));
 };
 // Distances are expressed in the same screen units as the globe radius.
 const float thickness=clamp(r*.006f,1.6f,5.2f)*(1-opening)+opening*clamp(r*.008f,1.6f,8.6f);
 auto rows=[&](int y0,int y1){
 for(int j=y0;j<y1;j++)for(int i=0;i<FRAME_W;i++){
 float x=(i/3.f-cx)/r,y=(cy-j/3.f)/r,q=1-x*x-y*y;
 auto dest=out+3*(j*FRAME_W+i);
 float shade=FRAME_H>FRAME_W ? .9f : 1-.67f*max(0.f,(j/3.f-525)/195.f)-.57f*max(0.f,(390-i/3.f)/390.f)*max(0.f,(235-j/3.f)/235.f);
 if(q<=0){
 // Use the tangent normal, independent of how far the pixel lies outside.
 float air=0;
 if(q*r>-22*thickness){
  float radius=sqrtf(1-q),d=r*(radius-1)/thickness;
  air=max((.24f-.12f*opening)*grade,illumination((x*sx+y*sy)/radius))*(.78f*expf(-d)+.22f*expf(-.42f*d));
 }
 float fi=i/3.f,fj=j/3.f;
 float v=skyLayer(fi,fj,10,.67f,.43f)+skyLayer(fi+31,fj+31,23,1.02f,.54f)+skyLayer(fi+101,fj+101,54,1.56f,.48f);
 float d=(fi+.54f*fj-580)/190, glow=expf(-d*d);
 float sky[]={4+10*glow+.8f*v,8+12*glow+.9f*v,19+23*glow+v};
 float rim[]={65,118,181},lit[]={94,149,209};
 for(int c=0;c<3;c++)dest[c]=min(255.f,0.78f*sky[c]+shade*air*(rim[c]+opening*(lit[c]-rim[c])));
 continue;}
 float z=sqrtf(q),v[3];
 for(int c=0;c<3;c++)v[c]=x*cam[3+c]+y*cam[6+c]+z*cam[9+c];
 float u=6750+2148.59173f*atan2f(v[1],v[0]),t=3375-2148.59173f*asinf(clamp(v[2],-1.f,1.f));
 int h=clamp(int(u),0,13498),k=clamp(int(t),0,6748);
 float a=u-h,b=t-k,fog=powf(1-z,4);
 auto p=tex+3*(k*13500+h);
 float rgb[3];
 for(int c=0;c<3;c++,p++)rgb[c]=(p[0]*(1-a)+p[3]*a)*(1-b)+(p[40500]*(1-a)+p[40503]*a)*b;
 float mu=v[0]*cam[12]+v[1]*cam[13]+v[2]*cam[14];

 // Continuous low-angle illumination, with diffuse twilight and a separate light mask.
 float direct=.5f*(mu+sqrtf(mu*mu+.0025f));
 float sky=smooth((mu+.24f)/.52f);
 float sun=.79f*sqrtf(direct)+.39f*sky;
 float lights=1.f-smooth((mu+.21f)/.26f);
 float dusk=1.f-smooth((mu+.10f)/.42f);
 float U=u*.4f,V=t*.4f;
 int m=clamp(int(U),0,5398),n=clamp(int(V),0,2698);
 float dayRGB[3];
 auto dp=day+3*(n*5400+m);float dx=U-m,dy=V-n;
 for(int c=0;c<3;c++,dp++){
 float C=(dp[0]*(1-dx)+dp[3]*dx)*(1-dy)+(dp[16200]*(1-dx)+dp[16203]*dx)*dy;
 float daylight=sun*(C*1.26f+(c==0?14:c==1?37:55));
 dayRGB[c]=daylight*(1.f-dusk*(c==0?.24f:c==1?.10f:0.f));
 }
 float exposure=1.f-float(cam[17])*smooth(mu/.24f);
 float lum=.22f*dayRGB[0]+.70f*dayRGB[1]+.08f*dayRGB[2];
 for(int c=0;c<3;c++){
 float target=lum*(c==0?.72f:c==1?.90f:1.08f);
 float daylight=(dayRGB[c]+(target-dayRGB[c])*.38f*grade)*(1.f-.24f*grade);
 constexpr float tint[]={.32f,.10f,.18f};
 daylight*=1-opening*tint[c];
 daylight*=exposure;
 float night=rgb[c]*lights*(1.f+.16f*grade);
 rgb[c]=sqrtf(night*night+daylight*daylight);}
 // Blend the grazing surface into the same atmospheric edge color as outside.
 float dim=opening*(1-smooth((mu+.2f)/.58f));
 rgb[0]*=1-.52f*dim;rgb[1]*=1-.48f*dim;rgb[2]*=1-.43f*dim;
 float edge=expf(-q*r/(3.5f*thickness));
 float scatter=max((.24f-.12f*opening)*grade,illumination(mu));
 float haze=scatter*(.61f*fog+.39f*edge);
 float surface=(.78f-.50f*fog)*(1-edge);
 dest[0]=min(255.f,shade*(6-2*dim+rgb[0]*surface+65*haze));
 dest[1]=min(255.f,shade*(14-9*dim-5*edge+rgb[1]*surface+118*haze));
 dest[2]=min(255.f,shade*(25-14*dim-7*edge+rgb[2]*surface+181*haze));
 }};
 const int workers=clamp(int(thread::hardware_concurrency()),1,12);
 vector<thread> pool;
 for(int k=1;k<workers;k++){
  pool.emplace_back(rows,FRAME_H*k/workers,FRAME_H*(k+1)/workers);
 }
 rows(0,FRAME_H/workers);
 for(auto& worker:pool)worker.join();
}
EXPORT void path(unsigned char*img,double*xy,int n,int col,float alpha,float width,float offset){
 if(alpha<=0.001f)return;
 float c[3]={float(col>>16),float((col>>8)&255),float(col&255)};
 // Shared coverage mask: every stripe thread only touches its own rows and clears what it set.
 static unsigned char mask[FRAME_W*FRAME_H];
 auto smooth=[](float t){t=clamp(t,0.f,1.f);return t*t*(3.f-2.f*t);};
 float halo=10.f,glow_amp=0.33f,hot_mix=0.f;
 if(alpha<=0.64f){
  halo=10.f;glow_amp=0.33f*(alpha/0.64f);hot_mix=0.f;
 }else if(alpha<=0.88f){
  float s=smooth((alpha-0.64f)/0.24f);
  halo=10.f+3.f*s;glow_amp=0.33f+0.10f*s;hot_mix=0.f;
 }else{
  float s=smooth((alpha-0.88f)/0.10f);
  halo=13.f+11.f*s;glow_amp=0.43f+0.38f*s;hot_mix=s;
 }
 float core=width*1.5f;
 float rad=core+halo;
 // Pre-cull: keep only visible, non-degenerate segments whose padded box touches the frame.
 struct Seg{float x,y,dx,dy,L2;int xa,xb,ya,yb;};
 vector<Seg> segs;segs.reserve(n>0?n:0);
 long long area=0;int min_y=FRAME_H-1,max_y=0;
 for(int i=1;i<n;i++){
  double *p=xy+3*i;
  if(p[2]<0||p[-1]<0)continue;
  float x=3*p[-3],y=3*p[-2],dx=3*p[0]-x,dy=3*p[1]-y,L=sqrtf(dx*dx+dy*dy);
  if(L<.0001f)continue;
  x-=offset*3*dy/L;y+=offset*3*dx/L;
  int xa=max(0,int(x+min(0.f,dx)-rad-1)),xb=min(FRAME_W-1,int(x+max(0.f,dx)+rad+1));
  int ya=max(0,int(y+min(0.f,dy)-rad-1)),yb=min(FRAME_H-1,int(y+max(0.f,dy)+rad+1));
  if(xa>xb||ya>yb)continue;
  segs.push_back({x,y,dx,dy,L*L,xa,xb,ya,yb});
  area+=(long long)(xb-xa+1)*(yb-ya+1);
  min_y=min(min_y,ya);max_y=max(max_y,yb);
 }
 if(segs.empty())return;
 const float rp=rad+.65f,rp2=rp*rp;
 auto run_stripe=[&](int y0,int y1){ // rows [y0,y1)
  vector<int> list;
  for(const Seg&s:segs){
   int va=max(s.ya,y0),vb=min(s.yb,y1-1);
   for(int v=va;v<=vb;v++)for(int u=s.xa;u<=s.xb;u++){
    float t=clamp(((u-s.x)*s.dx+(v-s.y)*s.dy)/s.L2,0.f,1.f),a=u-s.x-t*s.dx,b=v-s.y-t*s.dy;
    float d2=a*a+b*b;
    if(d2>=rp2)continue; // outside the capsule: coverage would be 0
    float coverage=clamp(rp-sqrtf(d2),0.f,rad);
    if(coverage<=0)continue;
    int pos=v*FRAME_W+u;int value=min(255,int(coverage*7.f));
    if(value>mask[pos]){if(!mask[pos])list.push_back(pos);mask[pos]=value;}
   }
  }
  for(int pos:list){
   auto d=img+3*pos;float x=mask[pos]/7.f-halo;
   float m=alpha*clamp(x,0.f,1.f),t=clamp(1+x/halo,0.f,1.f);
   float glow=t*t*t*glow_amp;
   for(int k=0;k<3;k++)d[k]+=glow*c[k]*(1.f-d[k]/255.f);
   for(int k=0;k<3;k++){float target=c[k]*(1.f-0.20f*hot_mix)+51.f*hot_mix;d[k]+=(target-d[k])*m;}
   mask[pos]=0;
  }
 };
 int workers=clamp(int(thread::hardware_concurrency()),1,6);
 int span=max_y-min_y+1;
 if(workers>1&&area>=120000&&span>=128){
  workers=min(workers,span/32);
  if(workers<2){run_stripe(min_y,max_y+1);return;}
  vector<thread> pool;
  auto bound=[&](int k){return min_y+int((long long)span*k/workers);};
  // Scoped threads only: no resident pool, so FreeLibrary never meets a live worker.
  for(int k=1;k<workers;k++)pool.emplace_back(run_stripe,bound(k),bound(k+1));
  run_stripe(bound(0),bound(1));
  for(auto&w:pool)w.join();
 }else run_stripe(min_y,max_y+1);
}
// Left-aligned HUD gradients. Keep the sky visible outside the projected globe,
// feathering the mask across twelve logical pixels at the atmospheric edge.
EXPORT void shade_overlay(unsigned char* img,const unsigned char* mask,int w,int h,int top,
                          float opacity,float cx,float cy,float radius){
 if(opacity<=.001f || top<0 || w<=0 || w>FRAME_W || radius<=0) return;
 const float inner=max(0.f,radius-6.f),outer=radius+6.f;
 const float span=1.f/(outer*outer-inner*inner);
 for(int j=0;j<min(h,FRAME_H-top);++j){
  const float dy=(j+top)/3.f-cy;
  const float edge=outer*outer-dy*dy;
  const auto* src=mask+4*w*j;
  auto* dst=img+3*FRAME_W*(j+top);
  for(int i=0;i<w;++i,src+=4,dst+=3){
   if(!src[3]) continue;
   const float dx=i/3.f-cx;
   const float land=clamp((edge-dx*dx)*span,0.f,1.f);
   const int a=int(src[3]*opacity*(.24f+.76f*land)+.5f);
   for(int c=0;c<3;++c)dst[c]=(dst[c]*(255-a)+src[c]*a+127)/255;
  }
 }
}

EXPORT void paste(unsigned char*img,unsigned char*s,int w,int h,float x,float y,float opacity){
 if(opacity<=0.001f||w<=1||h<=1)return;
 int ix=int(floorf(x)),iy=int(floorf(y));
 float dx=x-ix,dy=y-iy;
 if(dx>0.9999f){ix+=1;dx=0.f;}
 if(dy>0.9999f){iy+=1;dy=0.f;}
 const bool int_aligned=(dx<=1e-4f&&dy<=1e-4f);
 const int j0=max(1,-iy),j1=min(h,FRAME_H-iy);
 const int i0=max(1,-ix),i1=min(w,FRAME_W-ix);
 if(j0>=j1||i0>=i1)return;
 const bool opaque_layer=(opacity>=0.9999f);
 const uint32_t op_scale=uint32_t(lroundf(clamp(opacity,0.f,1.f)*(65536.f/255.f)));
 const float w00=(1.f-dx)*(1.f-dy),w10=dx*(1.f-dy),w01=(1.f-dx)*dy,w11=dx*dy;
 const float op_inv=opacity/255.f;
 const int stride_s=4*w;
 auto run_rows=[&](int ra,int rb){
  if(int_aligned){
   if(opaque_layer){
    for(int j=ra;j<rb;j++){
     auto p=s+stride_s*j+4*i0;
     auto d=img+3*((iy+j)*FRAME_W+ix+i0);
     for(int i=i0;i<i1;i++,p+=4,d+=3){
      const uint32_t a=p[3];
      if(!a)continue;
      if(a==255u){d[0]=p[0];d[1]=p[1];d[2]=p[2];continue;}
      const uint32_t ia=255u-a;
      d[0]=static_cast<unsigned char>((uint32_t(d[0])*ia+uint32_t(p[0])*a+127u)/255u);
      d[1]=static_cast<unsigned char>((uint32_t(d[1])*ia+uint32_t(p[1])*a+127u)/255u);
      d[2]=static_cast<unsigned char>((uint32_t(d[2])*ia+uint32_t(p[2])*a+127u)/255u);
     }
    }
   }else{
    for(int j=ra;j<rb;j++){
     auto p=s+stride_s*j+4*i0;
     auto d=img+3*((iy+j)*FRAME_W+ix+i0);
     for(int i=i0;i<i1;i++,p+=4,d+=3){
      const uint32_t a=p[3];
      if(!a)continue;
      const uint32_t w_fp=min(65536u,a*op_scale);
      const uint32_t inv_w=65536u-w_fp;
      d[0]=static_cast<unsigned char>((uint32_t(d[0])*inv_w+uint32_t(p[0])*w_fp+32768u)>>16);
      d[1]=static_cast<unsigned char>((uint32_t(d[1])*inv_w+uint32_t(p[1])*w_fp+32768u)>>16);
      d[2]=static_cast<unsigned char>((uint32_t(d[2])*inv_w+uint32_t(p[2])*w_fp+32768u)>>16);
     }
    }
   }
  }else{
   for(int j=ra;j<rb;j++){
    auto p=s+stride_s*j+4*i0;
    auto d=img+3*((iy+j)*FRAME_W+ix+i0);
    for(int i=i0;i<i1;i++,p+=4,d+=3){
     if((p[3]|p[-1]|p[3-stride_s]|p[-1-stride_s])==0)continue;
     float a=w00*p[3],b=w10*p[-1],c=w01*p[3-stride_s],e=w11*p[-1-stride_s];
     if(a+b+c+e<0.01f)continue;
     for(int k=0;k<3;k++){
      auto pk=p+k;
      float dk=float(d[k]);
      d[k]=static_cast<unsigned char>(clamp(dk+op_inv*(a*(pk[0]-dk)+b*(pk[-4]-dk)+c*(pk[-stride_s]-dk)+e*(pk[-4-stride_s]-dk)),0.f,255.f));
     }
    }
   }
  }
 };
 const int span=j1-j0;
 const long long area=static_cast<long long>(span)*(i1-i0);
 int workers=clamp(int(thread::hardware_concurrency()),1,6);
 if(workers>1&&area>=200000&&span>=64){
  workers=min(workers,span/32);
  if(workers>=2){
   vector<thread> pool;
   auto bound=[&](int k){return j0+int((long long)span*k/workers);};
   for(int k=1;k<workers;k++)pool.emplace_back(run_rows,bound(k),bound(k+1));
   run_rows(bound(0),bound(1));
   for(auto&t:pool)t.join();
   return;
  }
 }
 run_rows(j0,j1);
}

EXPORT void rgb_to_yuv420p(const unsigned char* rgb, unsigned char* yuv){
 if(!rgb||!yuv)return;
 constexpr int W=FRAME_W,H=FRAME_H,HW=W/2,HH=H/2;
 unsigned char* Y=yuv;
 unsigned char* U=yuv+W*H;
 unsigned char* V=U+HW*HH;
 auto run_pairs=[&](int p0,int p1){
  for(int j=p0;j<p1;j++){
   const unsigned char* row0=rgb+(2*j)*W*3;
   const unsigned char* row1=row0+W*3;
   unsigned char* yrow0=Y+(2*j)*W;
   unsigned char* yrow1=yrow0+W;
   unsigned char* urow=U+j*HW;
   unsigned char* vrow=V+j*HW;
   for(int i=0;i<HW;i++){
    const unsigned char* p00=row0+i*6;
    const unsigned char* p01=p00+3;
    const unsigned char* p10=row1+i*6;
    const unsigned char* p11=p10+3;
    int r00=p00[0],g00=p00[1],b00=p00[2];
    int r01=p01[0],g01=p01[1],b01=p01[2];
    int r10=p10[0],g10=p10[1],b10=p10[2];
    int r11=p11[0],g11=p11[1],b11=p11[2];
    yrow0[i*2+0]=static_cast<unsigned char>(clamp(((11966*r00+40254*g00+4064*b00+32768)>>16)+16,16,235));
    yrow0[i*2+1]=static_cast<unsigned char>(clamp(((11966*r01+40254*g01+4064*b01+32768)>>16)+16,16,235));
    yrow1[i*2+0]=static_cast<unsigned char>(clamp(((11966*r10+40254*g10+4064*b10+32768)>>16)+16,16,235));
    yrow1[i*2+1]=static_cast<unsigned char>(clamp(((11966*r11+40254*g11+4064*b11+32768)>>16)+16,16,235));
    int r4=r00+r01+r10+r11;
    int g4=g00+g01+g10+g11;
    int b4=b00+b01+b10+b11;
    urow[i]=static_cast<unsigned char>(clamp(((-6596*r4-22189*g4+28785*b4+131072)>>18)+128,16,240));
    vrow[i]=static_cast<unsigned char>(clamp(((28785*r4-26145*g4-2639*b4+131072)>>18)+128,16,240));
   }
  }
 };
 const int workers=clamp(int(thread::hardware_concurrency()),1,6);
 if(workers>1){
  vector<thread> pool;
  for(int k=1;k<workers;k++)pool.emplace_back(run_pairs,HH*k/workers,HH*(k+1)/workers);
  run_pairs(0,HH/workers);
  for(auto&t:pool)t.join();
 }else run_pairs(0,HH);
}
