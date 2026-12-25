file(GLOB materialx_source "${CMAKE_CURRENT_SOURCE_DIR}/*.cpp")
file(GLOB materialx_headers "${CMAKE_CURRENT_SOURCE_DIR}/*.h*")

mx_add_library(MaterialXRenderSlang
    SOURCE_FILES
        ${materialx_source}
    HEADER_FILES
        ${materialx_headers}
    MTLX_MODULES
        MaterialXGenSlang
        MaterialXRender
    EXPORT_DEFINE
        MATERIALX_RENDERSLANG_EXPORTS
    SKIP_INSTALL)

if(CMAKE_CONFIGURATION_TYPES)
    set(SLANG_RHI_BINARY_DIR ${CMAKE_RUNTIME_OUTPUT_DIRECTORY}/$<CONFIG>)
else()
    set(SLANG_RHI_BINARY_DIR ${CMAKE_RUNTIME_OUTPUT_DIRECTORY})
endif()
add_subdirectory(${MATERIALX_SLANG_RHI_SOURCE_DIR} build)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    target_compile_options(slang-rhi PRIVATE -Wno-error=shadow)
endif()
target_link_libraries(MaterialXRenderSlang PUBLIC slang-rhi)
