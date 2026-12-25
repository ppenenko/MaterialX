//
// Copyright Contributors to the MaterialX Project
// SPDX-License-Identifier: Apache-2.0
//

#include <MaterialXRenderSlang/SlangContext.h>
#include <MaterialXRenderSlang/SlangTypeUtils.h>
#include <MaterialXRenderSlang/SlangBlit.h>
#include <MaterialXRenderSlang/SlangShaderCache.h>
#include <string>
#include <fstream>

#if defined(_WIN32) || defined(_WIN64)
    #pragma push_macro("NOMINMAX")
    #undef NOMINMAX
    #define NOMINMAX
    #include <d3d12.h>
    #include <comdef.h>
    #pragma pop_macro("NOMINMAX")
#endif

MATERIALX_NAMESPACE_BEGIN

SlangContext::SlangContext(std::string_view deviceType,
                           bool useSoftwareAdapter,
                           const FilePath& shaderCachePath,
                           bool enableValidation) :
    _slangGlobalSession(nullptr)
{
    using namespace rhi;

    if (enableValidation)
    {
        rhi::getRHI()->enableDebugLayers();
    }

    if (SLANG_FAILED(slang::createGlobalSession(&_slangGlobalSession)) || !_slangGlobalSession)
    {
        throw ExceptionRenderError("Failed to create Slang global session");
    }

    _debugCallback = std::make_unique<SlangDebugCallback>();
    if (!shaderCachePath.isEmpty())
    {
        _shaderCache = new SlangShaderCache(shaderCachePath);
    }

    DeviceDesc deviceDesc = {};
    if (deviceType == "Default" || deviceType.empty())
    {
        deviceDesc.deviceType = DeviceType::Default;
    }
    else if (deviceType == "D3D12")
    {
        deviceDesc.deviceType = DeviceType::D3D12;
    }
    else if (deviceType == "Vulkan")
    {
        deviceDesc.deviceType = DeviceType::Vulkan;
    }
    else if (deviceType == "Metal")
    {
        deviceDesc.deviceType = DeviceType::Metal;
    }
    else if (deviceType == "WGPU")
    {
        deviceDesc.deviceType = DeviceType::WGPU;
    }
    else
    {
        throw ExceptionRenderError("Unknown deviceType request: " + std::string(deviceType));
    }

    if (useSoftwareAdapter)
    {
        IAdapter* softwareAdapter = nullptr;
        for (uint32_t i = 0;; ++i)
        {
            IAdapter* adapter = rhi::getRHI()->getAdapter(deviceDesc.deviceType, i);
            if (!adapter)
            {
                break;
            }
            if (adapter->getInfo().adapterType == AdapterType::Software)
            {
                softwareAdapter = adapter;
                break;
            }
        }
        if (!softwareAdapter)
        {
            throw ExceptionRenderError("No software adapter available for Slang deviceType: " + std::string(deviceType));
        }
        deviceDesc.adapter = softwareAdapter;
    }

    std::vector<const char*> searchPaths;
    std::vector<slang::PreprocessorMacroDesc> preprocessorMacros;
    std::vector<slang::CompilerOptionEntry> compilerOptions;

    slang::CompilerOptionEntry compilerOption;
    compilerOption.name = slang::CompilerOptionName::EmitSpirvDirectly;
    compilerOption.value.intValue0 = 1;
    compilerOptions.push_back(compilerOption);

    deviceDesc.slang.slangGlobalSession = _slangGlobalSession;
    deviceDesc.slang.searchPaths = searchPaths.data();
    deviceDesc.slang.searchPathCount = (uint32_t) searchPaths.size();
    deviceDesc.slang.preprocessorMacros = preprocessorMacros.data();
    deviceDesc.slang.preprocessorMacroCount = (uint32_t) preprocessorMacros.size();
    deviceDesc.slang.compilerOptionEntries = compilerOptions.data();
    deviceDesc.slang.compilerOptionEntryCount = (uint32_t) compilerOptions.size();
    deviceDesc.debugCallback = _debugCallback.get();
    deviceDesc.persistentShaderCache = _shaderCache.get();
    deviceDesc.enableValidation = enableValidation;

    rhi::Result res = rhi::getRHI()->createDevice(deviceDesc, _device.writeRef());
    if (SLANG_FAILED(res) || !_device)
    {
        throw ExceptionRenderError("Failed to create Slang RHI device for deviceType: " + std::string(deviceType));
    }

    _queue = _device->getQueue(rhi::QueueType::Graphics);
    if (!_queue)
    {
        throw ExceptionRenderError("Failed to get Graphics queue from Slang RHI device");
    }
    _blitter = std::make_shared<SlangBlit>(this);
}

SlangContext::~SlangContext()
{
    _blitter.reset();
}

SlangContextPtr SlangContext::create(std::string_view deviceType,
                                     bool useSoftwareAdapter,
                                     const FilePath& shaderCachePath,
                                     bool enableValidation)
{
    return std::make_shared<SlangContext>(deviceType, useSoftwareAdapter, shaderCachePath, enableValidation);
}

MATERIALX_NAMESPACE_END
