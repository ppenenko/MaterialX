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
# Manage installation from MaterialX so shared/Python builds get the runtime
# libraries without colliding with install(EXPORT MaterialX).
set(SLANG_RHI_INSTALL OFF CACHE BOOL "Install slang-rhi" FORCE)
add_subdirectory(${MATERIALX_SLANG_RHI_SOURCE_DIR} build)
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    foreach(_rhi_target slang-rhi slang-rhi-vma slang-rhi-d3d12ma)
        if(TARGET ${_rhi_target})
            target_compile_options(${_rhi_target} PRIVATE -Wno-error)
        endif()
    endforeach()
endif()
target_link_libraries(MaterialXRenderSlang PUBLIC slang-rhi)

if(NOT SKBUILD)
    if(NOT MATERIALX_BUILD_MONOLITHIC)
        install(TARGETS MaterialXRenderSlang
                ARCHIVE DESTINATION ${MATERIALX_INSTALL_LIB_PATH}
                LIBRARY DESTINATION ${MATERIALX_INSTALL_LIB_PATH}
                RUNTIME DESTINATION ${MATERIALX_INSTALL_BIN_PATH}
                FILE_SET mxHeaders DESTINATION ${MATERIALX_INSTALL_INCLUDE_PATH})
        if(MSVC)
            if(MATERIALX_BUILD_SHARED_LIBS)
                install(FILES $<TARGET_PDB_FILE:MaterialXRenderSlang>
                        DESTINATION ${MATERIALX_INSTALL_BIN_PATH} OPTIONAL)
            else()
                install(FILES "${CMAKE_LIBRARY_OUTPUT_DIRECTORY}/$<CONFIG>/$<TARGET_FILE_BASE_NAME:MaterialXRenderSlang>.pdb"
                        DESTINATION ${MATERIALX_INSTALL_LIB_PATH} OPTIONAL)
            endif()
        endif()
    endif()

    if(TARGET slang)
        if(WIN32)
            install(DIRECTORY $<TARGET_FILE_DIR:slang>/
                    DESTINATION ${MATERIALX_INSTALL_BIN_PATH}
                    FILES_MATCHING
                    PATTERN "slang*.dll"
                    PATTERN "dxcompiler.dll"
                    PATTERN "dxil.dll"
                    PATTERN "slang-llvm.dll" EXCLUDE
                    PATTERN "*" EXCLUDE)
            install(DIRECTORY ${SLANG_RHI_BINARY_DIR}/
                    DESTINATION ${MATERIALX_INSTALL_BIN_PATH}
                    OPTIONAL
                    FILES_MATCHING
                    PATTERN "dxcompiler.dll"
                    PATTERN "dxil.dll"
                    PATTERN "dawn.dll"
                    PATTERN "D3D12/*"
                    PATTERN "D3D12")
        elseif(APPLE)
            install(DIRECTORY $<TARGET_FILE_DIR:slang>/
                    DESTINATION ${MATERIALX_INSTALL_LIB_PATH}
                    FILES_MATCHING
                    PATTERN "libslang*.dylib"
                    PATTERN "libslang-llvm*" EXCLUDE
                    PATTERN "cmake" EXCLUDE
                    PATTERN "pkgconfig" EXCLUDE)
        else()
            install(DIRECTORY $<TARGET_FILE_DIR:slang>/
                    DESTINATION ${MATERIALX_INSTALL_LIB_PATH}
                    FILES_MATCHING
                    PATTERN "libslang*.so*"
                    PATTERN "libslang-llvm*" EXCLUDE
                    PATTERN "cmake" EXCLUDE
                    PATTERN "pkgconfig" EXCLUDE)
        endif()
    endif()
endif()
