cmake_minimum_required(VERSION 3.21)

project(hakoniwa-urban-mobility
    VERSION 0.1.0
    DESCRIPTION "Hakoniwa urban mobility scenario applications"
    LANGUAGES C CXX
)

include(CTest)

set(_runtime_default "${CMAKE_CURRENT_SOURCE_DIR}/../hakoniwa-robot-runtime")
set(_mujoco_robots_default "${CMAKE_CURRENT_SOURCE_DIR}/../hakoniwa-mujoco-robots")
set(_pdu_registry_default "${CMAKE_CURRENT_SOURCE_DIR}/../hakoniwa-pdu-registry")
set(_foundation_default
    "${CMAKE_CURRENT_SOURCE_DIR}/../hakoniwa-business-pack/work/foundation/install")

set(HAKONIWA_ROBOT_RUNTIME_ROOT "${_runtime_default}" CACHE PATH
    "Sibling checkout of hakoniwa-robot-runtime")
set(HAKONIWA_MUJOCO_ROBOTS_ROOT "${_mujoco_robots_default}" CACHE PATH
    "Sibling checkout of hakoniwa-mujoco-robots")
set(HAKONIWA_PDU_REGISTRY_ROOT "${_pdu_registry_default}" CACHE PATH
    "Sibling checkout of hakoniwa-pdu-registry")
set(HAKONIWA_FOUNDATION_PREFIX "${_foundation_default}" CACHE PATH
    "Hakoniwa Foundation installation")
option(HAKO_URBAN_ENABLE_VIEWER "Build the native MuJoCo viewer" ON)
# Builds the opt-in Robot Runtime Plant Directive path (Mirror + geom friction)
# by defining HAKONIWA_ROBOT_RUNTIME_ENABLE_PLANT_DIRECTIVE.
option(HAKO_URBAN_ENABLE_MIRROR
    "Build the opt-in Robot Runtime Plant Directive extension (Mirror, geom friction)" OFF)
foreach(required_path IN ITEMS
    "${HAKONIWA_ROBOT_RUNTIME_ROOT}/cmake/HakoniwaRobotRuntimeSources.cmake"
    "${HAKONIWA_MUJOCO_ROBOTS_ROOT}/src/CMakeLists.txt"
    "${HAKONIWA_PDU_REGISTRY_ROOT}/pdu/types/ackermann_msgs/pdu_cpptype_AckermannDrive.hpp"
    "${HAKONIWA_FOUNDATION_PREFIX}/include")
    if(NOT EXISTS "${required_path}")
        message(FATAL_ERROR "Required Urban Mobility dependency is missing: ${required_path}")
    endif()
endforeach()

find_package(hakoniwa-core CONFIG REQUIRED
    PATHS "${HAKONIWA_FOUNDATION_PREFIX}"
    NO_DEFAULT_PATH)

set(HAKO_USE_THIRDPARTY_HAKONIWA OFF CACHE BOOL "" FORCE)
set(HAKONIWA_INSTALL_PREFIX "${HAKONIWA_FOUNDATION_PREFIX}" CACHE PATH "" FORCE)
set(HAKONIWA_PDU_ENDPOINT_PREFIX "${HAKONIWA_FOUNDATION_PREFIX}" CACHE PATH "" FORCE)
set(HAKONIWA_EXTRA_PREFIX_PATH "${HAKONIWA_FOUNDATION_PREFIX}" CACHE STRING "" FORCE)
set(USE_VIEWER ${HAKO_URBAN_ENABLE_VIEWER} CACHE BOOL "" FORCE)
set(HAKO_BUILD_SENSOR_TESTS OFF CACHE BOOL "" FORCE)
set(HAKO_BUILD_CAMERA_SMOKE_TESTS OFF CACHE BOOL "" FORCE)

add_subdirectory(
    "${HAKONIWA_MUJOCO_ROBOTS_ROOT}/src"
    "${CMAKE_CURRENT_BINARY_DIR}/hakoniwa-mujoco-robots"
    EXCLUDE_FROM_ALL
)

function(hako_import_mujoco_variable output_variable source_variable)
    get_directory_property(value
        DIRECTORY "${HAKONIWA_MUJOCO_ROBOTS_ROOT}/src"
        DEFINITION "${source_variable}")
    if(NOT value)
        message(FATAL_ERROR "Could not import ${source_variable} from hakoniwa-mujoco-robots")
    endif()
    set(${output_variable} "${value}" PARENT_SCOPE)
endfunction()

hako_import_mujoco_variable(HAKO_MUJOCO_ROOT PROJECT_ROOT_DIR)
hako_import_mujoco_variable(HAKO_MUJOCO_INCLUDE MUJOCO_SOURCE_DIR)
hako_import_mujoco_variable(HAKO_MUJOCO_LIB_DIR MUJOCO_LIB_DIR)
hako_import_mujoco_variable(HAKO_MUJOCO_LIBRARY LIBMUJOCO)
hako_import_mujoco_variable(HAKO_PDU_TYPES_INCLUDE HAKO_PDU_TYPES_INCLUDE_DIR)

find_library(HAKO_PDU_ENDPOINT_LIBRARY
    NAMES hakoniwa_pdu_endpoint
    PATHS "${HAKONIWA_FOUNDATION_PREFIX}/lib"
    REQUIRED NO_DEFAULT_PATH)

include("${HAKONIWA_ROBOT_RUNTIME_ROOT}/cmake/HakoniwaRobotRuntimeSources.cmake")

function(hako_add_robot_plugins target)
    target_sources(${target} PRIVATE ${HAKO_RUNTIME_ROBOT_PLUGIN_SOURCES})
    target_include_directories(${target} SYSTEM BEFORE PRIVATE
        ${HAKONIWA_PDU_REGISTRY_ROOT}/pdu/types
        ${HAKO_PDU_TYPES_INCLUDE}
        ${HAKO_MUJOCO_ROOT}/thirdparty/nolman/single_include)
    target_link_libraries(${target} PRIVATE ${CMAKE_DL_LIBS})
endfunction()

add_executable(urban-car-hakoniwa-asset
    apps/car/urban-car-hakoniwa-asset.cpp
    ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
    ${HAKO_RUNTIME_ACTUATOR_COMPONENTS_SOURCES}
    ${HAKO_RUNTIME_SCALAR_PDU_COMMAND_SOURCES}
    ${HAKO_RUNTIME_HOLD_CONTROLLER_SOURCES}
    ${HAKO_RUNTIME_MOBILE_BASE_STATE_SOURCES}
    ${HAKO_RUNTIME_MUJOCO_PLANT_SOURCES}
    ${HAKO_RUNTIME_ACTUATOR_PDU_SOURCES}
    ${HAKO_RUNTIME_MOBILE_BASE_PDU_SOURCES}
    ${HAKO_RUNTIME_LOCKSTEP_GATE_SOURCES}
    ${HAKO_RUNTIME_RUNNER_FACTORY_SOURCES}
    ${HAKO_RUNTIME_HAKONIWA_ASSET_DRIVER_SOURCES}
    ${HAKO_RUNTIME_HAKONIWA_RUNNER_SOURCES}
    ${HAKO_RUNTIME_MANIFEST_FACTORY_SOURCES}
    ${HAKO_RUNTIME_ACTUATOR_MANIFEST_SOURCES}
    ${HAKO_RUNTIME_MOBILE_BASE_MANIFEST_SOURCES}
    ${HAKO_MUJOCO_ROOT}/src/config/asset_manifest.cpp
)

target_sources(urban-car-hakoniwa-asset PRIVATE
    ${HAKO_RUNTIME_ACKERMANN_STEP_READER_SOURCES}
    ${HAKO_RUNTIME_PERSON_STEP_READER_SOURCES}
    ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES}
    ${HAKO_RUNTIME_CORE_ASYNC_SERVER_SOURCES}
    ${HAKO_RUNTIME_CONTROLLER_PLUGIN_SOURCES}
    ${HAKO_RUNTIME_CONTROLLER_PLUGIN_MANIFEST_SOURCES})
hako_add_robot_plugins(urban-car-hakoniwa-asset)

if(HAKO_URBAN_ENABLE_MIRROR)
    target_sources(urban-car-hakoniwa-asset PRIVATE
        ${HAKO_RUNTIME_MIRROR_RUNTIME_SOURCES}
        ${HAKO_RUNTIME_GEOM_FRICTION_SOURCES}
        ${HAKO_RUNTIME_PLANT_DIRECTIVE_MANIFEST_SOURCES}
        ${HAKO_RUNTIME_PLANT_DIRECTIVE_PDU_SOURCES})
endif()

set_target_properties(urban-car-hakoniwa-asset PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
if(CMAKE_CONFIGURATION_TYPES)
    foreach(config IN LISTS CMAKE_CONFIGURATION_TYPES)
        string(TOUPPER "${config}" config_upper)
        set_target_properties(urban-car-hakoniwa-asset PROPERTIES
            "RUNTIME_OUTPUT_DIRECTORY_${config_upper}" "${CMAKE_BINARY_DIR}/bin")
    endforeach()
endif()
# What this plant is built with, next to it, including for packaged plants.
if(HAKO_URBAN_ENABLE_MIRROR)
    set(_urban_plant_directive true)
else()
    set(_urban_plant_directive false)
endif()
file(CONFIGURE OUTPUT "${CMAKE_BINARY_DIR}/bin/urban-car-hakoniwa-asset.features.json"
    CONTENT "{\n  \"schema_version\": 1,\n  \"plant_directive\": @_urban_plant_directive@,\n  \"service_plugins\": true\n}\n"
    @ONLY)
target_compile_features(urban-car-hakoniwa-asset PRIVATE cxx_std_20)
target_compile_definitions(urban-car-hakoniwa-asset PRIVATE
    ${HAKO_RUNTIME_MOBILE_BASE_DEFINE}=1
    # --lockstep-input (repeatable P0 runs; off unless the option is given)
    ${HAKO_RUNTIME_LOCKSTEP_DEFINE}=1
    ${HAKO_RUNTIME_CONTROLLER_PLUGIN_DEFINE}=1
    ${HAKO_RUNTIME_PLANT_DIRECTIVE_DEFINE}=$<BOOL:${HAKO_URBAN_ENABLE_MIRROR}>
    HAKO_URBAN_ENABLE_VIEWER=$<BOOL:${HAKO_URBAN_ENABLE_VIEWER}>)
target_include_directories(urban-car-hakoniwa-asset PRIVATE
    ${HAKO_RUNTIME_INCLUDE_DIR}
    ${HAKO_RUNTIME_SRC_DIR}
    ${HAKO_MUJOCO_ROOT}/src
    ${HAKO_MUJOCO_ROOT}/include
    ${HAKO_RUNTIME_FOUNDATION_INCLUDE_DIR}
    ${HAKO_RUNTIME_FOUNDATION_HAKONIWA_INCLUDE_DIR}
    ${HAKONIWA_PDU_REGISTRY_ROOT}/pdu/types
    ${HAKO_PDU_TYPES_INCLUDE})
target_include_directories(urban-car-hakoniwa-asset SYSTEM PRIVATE
    ${HAKO_MUJOCO_INCLUDE}
    ${HAKO_MUJOCO_ROOT}/thirdparty/nolman/single_include)
if(HAKO_MUJOCO_LIB_DIR)
    target_link_directories(urban-car-hakoniwa-asset PRIVATE ${HAKO_MUJOCO_LIB_DIR})
endif()
target_link_libraries(urban-car-hakoniwa-asset PRIVATE
    mujoco-common
    ${HAKO_MUJOCO_LIBRARY}
    hakoniwa-core::assets
    hakoniwa-core::conductor
    ${HAKO_PDU_ENDPOINT_LIBRARY})

# Sensors are opt-in (Robot Runtime docs/configuration.md 3.4). The sensor
# stage runs in this process, on the same MuJoCo world as the cars, and casts
# its rays at the city. The application lists the sensor implementations it
# links by name; "reference" (true values, hakoniwa-sensor-adapter) is built
# from source, the others come as libraries.
option(HAKO_URBAN_ENABLE_SENSOR "Build the Robot Runtime sensor stage into the car plant" OFF)
set(HAKO_URBAN_SENSOR_ADAPTER_ROOT
    "${CMAKE_CURRENT_SOURCE_DIR}/../hakoniwa-sensor-adapter" CACHE PATH
    "Checkout of hakoniwa-sensor-adapter (header-only interfaces + reference implementation)")
set(HAKO_URBAN_SENSOR_IMPLEMENTATIONS "reference" CACHE STRING
    "Names of the linked sensor implementations, for example reference;hakoniwa")
set(HAKO_URBAN_SENSOR_LIBRARIES "" CACHE STRING
    "Libraries of the listed sensor implementations other than reference")
set(HAKO_URBAN_RAY_CASTER_PROVIDER "" CACHE STRING
    "Name of a linked sensor implementation whose ray caster provider casts the rays (empty: the world's own)")
if(HAKO_URBAN_ENABLE_SENSOR)
    if(NOT EXISTS "${HAKO_URBAN_SENSOR_ADAPTER_ROOT}/include/hakoniwa/sensor_adapter/sensor_adapter_implementation.hpp")
        message(FATAL_ERROR "hakoniwa-sensor-adapter with sensor_adapter_implementation.hpp not found: "
            "${HAKO_URBAN_SENSOR_ADAPTER_ROOT}")
    endif()
    if(HAKO_URBAN_SENSOR_IMPLEMENTATIONS STREQUAL "")
        message(FATAL_ERROR "HAKO_URBAN_ENABLE_SENSOR needs at least one sensor implementation"
            " (HAKO_URBAN_SENSOR_IMPLEMENTATIONS)")
    endif()
    set(_urban_sensor_declarations "")
    set(_urban_sensor_registrations "")
    foreach(_urban_sensor_name IN LISTS HAKO_URBAN_SENSOR_IMPLEMENTATIONS)
        if(NOT _urban_sensor_name MATCHES "^[A-Za-z_][A-Za-z0-9_]*$")
            message(FATAL_ERROR "sensor implementation name is not a C identifier: ${_urban_sensor_name}")
        endif()
        string(APPEND _urban_sensor_declarations
            "HAKO_SENSOR_ADAPTER_DECLARE_IMPLEMENTATION(${_urban_sensor_name});\n")
        string(APPEND _urban_sensor_registrations
            "    add(HAKO_SENSOR_ADAPTER_IMPLEMENTATION_ENTRY(${_urban_sensor_name})());\n")
    endforeach()
    if(NOT HAKO_URBAN_RAY_CASTER_PROVIDER STREQUAL "")
        if(NOT HAKO_URBAN_RAY_CASTER_PROVIDER MATCHES "^[A-Za-z_][A-Za-z0-9_]*$")
            message(FATAL_ERROR "ray caster provider name is not a C identifier: ${HAKO_URBAN_RAY_CASTER_PROVIDER}")
        endif()
        string(APPEND _urban_sensor_declarations
            "HAKO_RAY_CASTER_PROVIDER_DECLARE(${HAKO_URBAN_RAY_CASTER_PROVIDER});\n")
        string(APPEND _urban_sensor_registrations
            "    set_provider(HAKO_RAY_CASTER_PROVIDER_ENTRY(${HAKO_URBAN_RAY_CASTER_PROVIDER})());\n")
    endif()
    set(_urban_sensor_registration_source
        "${CMAKE_CURRENT_BINARY_DIR}/generated/sensor_implementations.cpp")
    file(WRITE "${_urban_sensor_registration_source}.in"
"// Generated by CMake from HAKO_URBAN_SENSOR_IMPLEMENTATIONS. Do not edit.
#include \"runtime/sensor/sensor_registry.hpp\"

#include <cstdlib>
#include <iostream>
#include <string>

${_urban_sensor_declarations}
namespace {
void add(const ::hakoniwa::sensor_adapter::SensorAdapterImplementation* implementation)
{
    std::string error;
    if (!::hakoniwa::robot_runtime::runtime::sensor::sensor_implementation_registry().add(
            implementation, &error)) {
        std::cerr << \"[ERROR] \" << error << std::endl;
        std::abort();
    }
}
[[maybe_unused]] void set_provider(const ::hakoniwa::sensor_adapter::RayCasterProvider* provider)
{
    std::string error;
    if (!::hakoniwa::robot_runtime::runtime::sensor::sensor_implementation_registry().set_ray_caster_provider(
            provider, &error)) {
        std::cerr << \"[ERROR] \" << error << std::endl;
        std::abort();
    }
}
const bool registered = [] {
${_urban_sensor_registrations}    return true;
}();
} // namespace
")
    configure_file("${_urban_sensor_registration_source}.in"
        "${_urban_sensor_registration_source}" COPYONLY)
    target_sources(urban-car-hakoniwa-asset PRIVATE
        "${_urban_sensor_registration_source}"
        ${HAKO_RUNTIME_SENSOR_REGISTRY_SOURCES}
        ${HAKO_RUNTIME_SENSOR_PUBLISHERS_SOURCES}
        ${HAKO_RUNTIME_SENSOR_MUJOCO_SOURCES}
        ${HAKO_RUNTIME_SENSOR_PDU_SOURCES}
        ${HAKO_RUNTIME_SENSOR_MANIFEST_SOURCES})
    if("reference" IN_LIST HAKO_URBAN_SENSOR_IMPLEMENTATIONS)
        set(_urban_sensor_reference_source
            "${HAKO_URBAN_SENSOR_ADAPTER_ROOT}/src/reference/reference_implementation.cpp")
        if(NOT EXISTS "${_urban_sensor_reference_source}")
            message(FATAL_ERROR "the reference sensor implementation is not in this hakoniwa-sensor-adapter: "
                "${_urban_sensor_reference_source}")
        endif()
        target_sources(urban-car-hakoniwa-asset PRIVATE "${_urban_sensor_reference_source}")
    endif()
    target_compile_definitions(urban-car-hakoniwa-asset PRIVATE
        ${HAKO_RUNTIME_SENSOR_DEFINE}=1
        ${HAKO_RUNTIME_SENSOR_CATALOG_DEFINITION}
        # The world's ray caster and image renderer (hakoniwa-mujoco-robots).
        HAKO_MUJOCO_ROBOTS_ENABLE_RAY_CASTER
        HAKO_MUJOCO_ROBOTS_ENABLE_IMAGE_RENDERER)
    target_include_directories(urban-car-hakoniwa-asset PRIVATE
        ${HAKO_URBAN_SENSOR_ADAPTER_ROOT}/include)
    # JPEG for sensor_msgs/CompressedImage (stb_image_write, vendored in the Runtime);
    # GLFW headers of the viewer library for the image renderer.
    target_include_directories(urban-car-hakoniwa-asset SYSTEM PRIVATE
        ${HAKO_RUNTIME_THIRD_PARTY_INCLUDE_DIR}
        $<TARGET_PROPERTY:mujoco-common,INTERFACE_INCLUDE_DIRECTORIES>)
    target_link_libraries(urban-car-hakoniwa-asset PRIVATE ${HAKO_URBAN_SENSOR_LIBRARIES})
endif()

if(WIN32)
    # The Launcher starts this executable from outside the build tree. Stage
    # its runtime DLL closure next to the executable so Windows can resolve
    # MuJoCo and any other shared runtime dependencies before main() runs.
    file(GLOB _urban_foundation_runtime_dlls CONFIGURE_DEPENDS
        "${HAKONIWA_FOUNDATION_PREFIX}/bin/*.dll")
    include("${CMAKE_CURRENT_SOURCE_DIR}/cmake/StageRuntimeDlls.cmake")
    # The Foundation may change without changing the import libraries or
    # relinking the plant. The fixed bin directory is also used by multi-config builds.
    hako_stage_runtime_dlls(urban_foundation_runtime_dlls "${CMAKE_BINARY_DIR}/bin"
        ${_urban_foundation_runtime_dlls})
    add_dependencies(urban-car-hakoniwa-asset urban_foundation_runtime_dlls)
    # Retain the link-time closure and Foundation-last ordering on an actual
    # relink. The independent staging target handles the no-relink case.
    add_custom_command(TARGET urban-car-hakoniwa-asset POST_BUILD
        COMMAND ${CMAKE_COMMAND} -E copy_if_different
            $<TARGET_RUNTIME_DLLS:urban-car-hakoniwa-asset>
            $<TARGET_FILE_DIR:urban-car-hakoniwa-asset>
        COMMAND ${CMAKE_COMMAND} -E copy_if_different
            "$<TARGET_FILE:MuJoCo::mujoco>"
            $<TARGET_FILE_DIR:urban-car-hakoniwa-asset>
        COMMAND ${CMAKE_COMMAND} -E copy_if_different
            ${_urban_foundation_runtime_dlls}
            $<TARGET_FILE_DIR:urban-car-hakoniwa-asset>
        COMMAND_EXPAND_LISTS)
endif()

if(MSVC)
    target_compile_options(urban-car-hakoniwa-asset PRIVATE
        /W4 /external:W0 /wd4710 /wd4711 /wd5220 /wd5247)
endif()

if(BUILD_TESTING)
    add_executable(hako-mirror-mujoco-plant-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_mirror_mujoco_plant.cpp
        ${HAKO_RUNTIME_MUJOCO_PLANT_SOURCES})
    target_compile_features(hako-mirror-mujoco-plant-test PRIVATE cxx_std_20)
    target_compile_definitions(hako-mirror-mujoco-plant-test PRIVATE
        ${HAKO_RUNTIME_PLANT_DIRECTIVE_DEFINE}=1)
    target_include_directories(hako-mirror-mujoco-plant-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR}
        ${HAKO_MUJOCO_ROOT}/src
        ${HAKO_MUJOCO_ROOT}/include)
    target_include_directories(hako-mirror-mujoco-plant-test SYSTEM PRIVATE
        ${HAKO_MUJOCO_INCLUDE})
    if(HAKO_MUJOCO_LIB_DIR)
        target_link_directories(hako-mirror-mujoco-plant-test PRIVATE
            ${HAKO_MUJOCO_LIB_DIR})
    endif()
    target_link_libraries(hako-mirror-mujoco-plant-test PRIVATE
        mujoco-common
        ${HAKO_MUJOCO_LIBRARY})

    add_executable(hako-mirror-configuration-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_mirror_configuration.cpp
        ${HAKO_RUNTIME_ACTUATOR_MANIFEST_SOURCES}
        ${HAKO_RUNTIME_PLANT_DIRECTIVE_MANIFEST_SOURCES})
    target_compile_features(hako-mirror-configuration-test PRIVATE cxx_std_20)
    target_compile_definitions(hako-mirror-configuration-test PRIVATE
        ${HAKO_RUNTIME_PLANT_DIRECTIVE_DEFINE}=1)
    target_include_directories(hako-mirror-configuration-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR}
        ${HAKO_MUJOCO_ROOT}/thirdparty/nolman/single_include)

    add_executable(hako-mirror-runtime-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_mirror_runtime.cpp
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
        ${HAKO_RUNTIME_MIRROR_RUNTIME_SOURCES})
    target_compile_features(hako-mirror-runtime-test PRIVATE cxx_std_20)
    target_compile_definitions(hako-mirror-runtime-test PRIVATE
        ${HAKO_RUNTIME_PLANT_DIRECTIVE_DEFINE}=1)
    target_include_directories(hako-mirror-runtime-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR})

    add_executable(hako-geom-friction-mujoco-plant-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_geom_friction_mujoco_plant.cpp
        ${HAKO_RUNTIME_MUJOCO_PLANT_SOURCES})
    target_compile_features(hako-geom-friction-mujoco-plant-test PRIVATE cxx_std_20)
    target_compile_definitions(hako-geom-friction-mujoco-plant-test PRIVATE
        ${HAKO_RUNTIME_PLANT_DIRECTIVE_DEFINE}=1)
    target_include_directories(hako-geom-friction-mujoco-plant-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR}
        ${HAKO_MUJOCO_ROOT}/src
        ${HAKO_MUJOCO_ROOT}/include)
    target_include_directories(hako-geom-friction-mujoco-plant-test SYSTEM PRIVATE
        ${HAKO_MUJOCO_INCLUDE})
    if(HAKO_MUJOCO_LIB_DIR)
        target_link_directories(hako-geom-friction-mujoco-plant-test PRIVATE
            ${HAKO_MUJOCO_LIB_DIR})
    endif()
    target_link_libraries(hako-geom-friction-mujoco-plant-test PRIVATE
        mujoco-common
        ${HAKO_MUJOCO_LIBRARY})
    hako_add_robot_plugins(hako-geom-friction-mujoco-plant-test)

    add_executable(hako-geom-friction-configuration-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_geom_friction_configuration.cpp
        ${HAKO_RUNTIME_ACTUATOR_MANIFEST_SOURCES}
        ${HAKO_RUNTIME_PLANT_DIRECTIVE_MANIFEST_SOURCES})
    target_compile_features(hako-geom-friction-configuration-test PRIVATE cxx_std_20)
    target_compile_definitions(hako-geom-friction-configuration-test PRIVATE
        ${HAKO_RUNTIME_PLANT_DIRECTIVE_DEFINE}=1)
    target_include_directories(hako-geom-friction-configuration-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR}
        ${HAKO_MUJOCO_ROOT}/thirdparty/nolman/single_include)

    add_executable(hako-geom-friction-runtime-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_geom_friction_runtime.cpp
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
        ${HAKO_RUNTIME_ACTUATOR_COMPONENTS_SOURCES}
        ${HAKO_RUNTIME_SCALAR_PDU_COMMAND_SOURCES}
        ${HAKO_RUNTIME_MIRROR_RUNTIME_SOURCES}
        ${HAKO_RUNTIME_HOLD_CONTROLLER_SOURCES}
        ${HAKO_RUNTIME_GEOM_FRICTION_SOURCES})
    target_compile_features(hako-geom-friction-runtime-test PRIVATE cxx_std_20)
    target_compile_definitions(hako-geom-friction-runtime-test PRIVATE
        ${HAKO_RUNTIME_PLANT_DIRECTIVE_DEFINE}=1)
    target_include_directories(hako-geom-friction-runtime-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR})

    add_executable(hako-mobile-base-runtime-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_mobile_base_runtime.cpp
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
        ${HAKO_RUNTIME_SCALAR_PDU_COMMAND_SOURCES}
        ${HAKO_RUNTIME_ACTUATOR_COMPONENTS_SOURCES}
        ${HAKO_RUNTIME_HOLD_CONTROLLER_SOURCES}
        ${HAKO_RUNTIME_MOBILE_BASE_STATE_SOURCES}
        ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES})
    hako_add_robot_plugins(hako-mobile-base-runtime-test)
    target_compile_features(hako-mobile-base-runtime-test PRIVATE cxx_std_20)
    target_compile_definitions(hako-mobile-base-runtime-test PRIVATE
        ${HAKO_RUNTIME_MOBILE_BASE_DEFINE}=1)
    target_include_directories(hako-mobile-base-runtime-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR})
    add_test(NAME hako-mobile-base-runtime-contract
        COMMAND hako-mobile-base-runtime-test)
    add_executable(hako-lockstep-driver-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_hakoniwa_asset_driver_lockstep.cpp
        ${HAKO_RUNTIME_HAKONIWA_ASSET_DRIVER_SOURCES})
    target_compile_features(hako-lockstep-driver-test PRIVATE cxx_std_20)
    target_include_directories(hako-lockstep-driver-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR})
    target_link_libraries(hako-lockstep-driver-test PRIVATE hakoniwa-core::assets)
    add_test(NAME hako-lockstep-driver-contract
        COMMAND hako-lockstep-driver-test)
    add_test(NAME hako-rpc-service-config-generator-contract
        COMMAND
            "${HAKONIWA_FOUNDATION_PREFIX}/python/bin/python3"
            "${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_gen_rpc_service_config.py")
    add_test(NAME hako-rpc-step-golden-comparison-contract
        COMMAND
            "${HAKONIWA_FOUNDATION_PREFIX}/python/bin/python3"
            "${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/test_check_step_goldens.py")

    add_executable(hako-person-step-plant-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_person_step.cpp
        ${HAKO_RUNTIME_PERSON_STEP_READER_SOURCES}
        ${HAKO_RUNTIME_ACKERMANN_STEP_READER_SOURCES}
        ${HAKO_RUNTIME_MUJOCO_PLANT_SOURCES})
    target_compile_features(hako-person-step-plant-test PRIVATE cxx_std_20)
    target_include_directories(hako-person-step-plant-test PRIVATE
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR}
        ${HAKO_MUJOCO_ROOT}/src
        ${HAKO_MUJOCO_ROOT}/include
        ${HAKO_PDU_TYPES_INCLUDE})
    target_include_directories(hako-person-step-plant-test SYSTEM PRIVATE
        ${HAKO_MUJOCO_INCLUDE})
    if(HAKO_MUJOCO_LIB_DIR)
        target_link_directories(hako-person-step-plant-test PRIVATE
            ${HAKO_MUJOCO_LIB_DIR})
    endif()
    target_link_libraries(hako-person-step-plant-test PRIVATE
        mujoco-common
        ${HAKO_MUJOCO_LIBRARY}
        hakoniwa-core::assets)
    add_test(NAME hako-person-step-plant-contract
        COMMAND hako-person-step-plant-test)
    hako_add_robot_plugins(hako-person-step-plant-test)
    add_test(NAME hako-person-step-service-contract
        COMMAND hako-person-step-plant-test --service)
    add_executable(hako-ackermann-rpc-integration-client
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/ackermann_rpc_client.cpp)
    target_compile_features(hako-ackermann-rpc-integration-client PRIVATE cxx_std_20)
    target_include_directories(hako-ackermann-rpc-integration-client PRIVATE
        ${HAKONIWA_PDU_REGISTRY_ROOT}/pdu/types ${HAKO_PDU_TYPES_INCLUDE})
    target_link_libraries(hako-ackermann-rpc-integration-client PRIVATE
        hakoniwa-core::shakoc)

    add_executable(hako-person-rpc-integration-server
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/person_rpc_server.cpp
        ${HAKO_RUNTIME_PERSON_STEP_READER_SOURCES}
        ${HAKO_RUNTIME_ACKERMANN_STEP_READER_SOURCES}
        ${HAKO_RUNTIME_HAKONIWA_ASSET_DRIVER_SOURCES})
    target_compile_features(hako-person-rpc-integration-server PRIVATE cxx_std_20)
    target_include_directories(hako-person-rpc-integration-server PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR}
        ${HAKO_PDU_TYPES_INCLUDE})
    target_link_libraries(hako-person-rpc-integration-server PRIVATE
        hakoniwa-core::assets)

    add_executable(hako-person-rpc-integration-client
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/person_rpc_client.cpp)
    target_compile_features(hako-person-rpc-integration-client PRIVATE cxx_std_20)
    target_include_directories(hako-person-rpc-integration-client PRIVATE
        ${HAKO_PDU_TYPES_INCLUDE})
    target_link_libraries(hako-person-rpc-integration-client PRIVATE
        hakoniwa-core::shakoc)

    target_compile_definitions(hako-person-rpc-integration-server PRIVATE
        ${HAKO_RUNTIME_LOCKSTEP_DEFINE}=1)
    target_sources(hako-person-rpc-integration-server PRIVATE
        ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES}
        ${HAKO_RUNTIME_CORE_ASYNC_SERVER_SOURCES}
        ${HAKO_RUNTIME_LOCKSTEP_GATE_SOURCES}
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES})
    hako_add_robot_plugins(hako-person-rpc-integration-server)
    add_executable(hako-async-rpc-integration-conductor
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/async_rpc_conductor.cpp)
    target_compile_features(hako-async-rpc-integration-conductor PRIVATE cxx_std_20)
    target_include_directories(hako-async-rpc-integration-conductor PRIVATE
        ${HAKO_RUNTIME_FOUNDATION_HAKONIWA_INCLUDE_DIR})
    target_link_libraries(hako-async-rpc-integration-conductor PRIVATE
        hakoniwa-core::conductor)

    if(UNIX)
        add_test(NAME hako-person-step-service-integration
            COMMAND bash
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/test_person_step_service.bash
                ${CMAKE_CURRENT_BINARY_DIR}
                ${HAKONIWA_FOUNDATION_PREFIX}
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration)
        set_tests_properties(hako-person-step-service-integration PROPERTIES
            TIMEOUT 60 LABELS integration)
        add_executable(hako-async-service-reply-server
            ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/async_service_reply_server.cpp
            ${HAKO_RUNTIME_HAKONIWA_ASSET_DRIVER_SOURCES}
            ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
            ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES}
            ${HAKO_RUNTIME_CORE_ASYNC_SERVER_SOURCES})
        target_compile_features(hako-async-service-reply-server PRIVATE cxx_std_20)
        target_include_directories(hako-async-service-reply-server PRIVATE
            ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests
            ${HAKO_RUNTIME_INCLUDE_DIR}
            ${HAKO_RUNTIME_SRC_DIR}
            ${HAKO_PDU_TYPES_INCLUDE})
        target_link_libraries(hako-async-service-reply-server PRIVATE hakoniwa-core::assets)

        add_executable(hako-async-service-reply-client
            ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/async_service_reply_client.cpp)
        target_compile_features(hako-async-service-reply-client PRIVATE cxx_std_20)
        target_include_directories(hako-async-service-reply-client PRIVATE
            ${HAKO_PDU_TYPES_INCLUDE})
        target_link_libraries(hako-async-service-reply-client PRIVATE hakoniwa-core::shakoc)

        add_test(NAME hako-async-service-reply-integration
            COMMAND bash
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/test_async_service_reply.bash
                ${CMAKE_CURRENT_BINARY_DIR}
                ${HAKONIWA_FOUNDATION_PREFIX}
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration)
        set_tests_properties(hako-async-service-reply-integration PROPERTIES
            TIMEOUT 60
            LABELS integration)
        foreach(scenario IN ITEMS long busy cancel)
            add_test(NAME hako-async-service-${scenario}-integration
                COMMAND bash
                    ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/test_async_service_reply.bash
                    ${CMAKE_CURRENT_BINARY_DIR}
                    ${HAKONIWA_FOUNDATION_PREFIX}
                    ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration
                    ${scenario})
            set_tests_properties(hako-async-service-${scenario}-integration PROPERTIES
                TIMEOUT 60
                LABELS integration)
        endforeach()

        add_executable(hako-async-service-lockstep-server
            ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/async_service_lockstep_server.cpp
            ${HAKO_RUNTIME_HAKONIWA_ASSET_DRIVER_SOURCES}
            ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
            ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES}
            ${HAKO_RUNTIME_CORE_ASYNC_SERVER_SOURCES}
            ${HAKO_RUNTIME_LOCKSTEP_GATE_SOURCES})
        target_compile_features(hako-async-service-lockstep-server PRIVATE cxx_std_20)
        target_compile_definitions(hako-async-service-lockstep-server PRIVATE
            ${HAKO_RUNTIME_LOCKSTEP_DEFINE}=1)
        target_include_directories(hako-async-service-lockstep-server PRIVATE
            ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests
            ${HAKO_RUNTIME_INCLUDE_DIR} ${HAKO_RUNTIME_SRC_DIR} ${HAKO_PDU_TYPES_INCLUDE})
        target_link_libraries(hako-async-service-lockstep-server PRIVATE hakoniwa-core::assets)

        add_executable(hako-async-service-lockstep-client
            ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/async_service_lockstep_client.cpp)
        target_compile_features(hako-async-service-lockstep-client PRIVATE cxx_std_20)
        target_link_libraries(hako-async-service-lockstep-client PRIVATE hakoniwa-core::shakoc)

        foreach(scenario IN ITEMS deterministic timeout)
            add_test(NAME hako-async-service-lockstep-${scenario}-integration
                COMMAND bash
                    ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/test_async_service_lockstep.bash
                    ${CMAKE_CURRENT_BINARY_DIR}
                    ${HAKONIWA_FOUNDATION_PREFIX}
                    ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration
                    ${scenario})
            set_tests_properties(hako-async-service-lockstep-${scenario}-integration PROPERTIES
                TIMEOUT 60
                LABELS integration)
        endforeach()

        add_executable(hako-ackermann-step-service-server
            ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/ackermann_step_service_server.cpp
            ${HAKO_RUNTIME_ACKERMANN_STEP_READER_SOURCES}
            ${HAKO_RUNTIME_HAKONIWA_ASSET_DRIVER_SOURCES}
            ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
            ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES}
            ${HAKO_RUNTIME_CORE_ASYNC_SERVER_SOURCES}
            ${HAKO_RUNTIME_LOCKSTEP_GATE_SOURCES})
        hako_add_robot_plugins(hako-ackermann-step-service-server)
        target_compile_features(hako-ackermann-step-service-server PRIVATE cxx_std_20)
        target_compile_definitions(hako-ackermann-step-service-server PRIVATE
            ${HAKO_RUNTIME_LOCKSTEP_DEFINE}=1)
        target_include_directories(hako-ackermann-step-service-server PRIVATE
            ${HAKO_RUNTIME_INCLUDE_DIR} ${HAKO_RUNTIME_SRC_DIR}
            ${HAKONIWA_PDU_REGISTRY_ROOT}/pdu/types ${HAKO_PDU_TYPES_INCLUDE})
        target_link_libraries(hako-ackermann-step-service-server PRIVATE hakoniwa-core::assets)
        add_test(NAME hako-ackermann-step-service-integration
            COMMAND bash
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/test_ackermann_step_service.bash
                ${CMAKE_CURRENT_BINARY_DIR}
                ${HAKONIWA_FOUNDATION_PREFIX}
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration)
        set_tests_properties(hako-ackermann-step-service-integration PROPERTIES
            TIMEOUT 60 LABELS integration)
        foreach(scenario IN ITEMS two timeout)
            add_test(NAME hako-ackermann-step-service-${scenario}-integration
                COMMAND bash
                    ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/test_ackermann_step_service.bash
                    ${CMAKE_CURRENT_BINARY_DIR}
                    ${HAKONIWA_FOUNDATION_PREFIX}
                    ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration
                    "" ${scenario})
            set_tests_properties(hako-ackermann-step-service-${scenario}-integration PROPERTIES
                TIMEOUT 60 LABELS integration)
        endforeach()
        add_executable(hako-ackermann-step-urban-client
            ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/ackermann_step_urban_client.cpp)
        target_compile_features(hako-ackermann-step-urban-client PRIVATE cxx_std_20)
        target_include_directories(hako-ackermann-step-urban-client PRIVATE
            ${HAKONIWA_PDU_REGISTRY_ROOT}/pdu/types)
        target_link_libraries(hako-ackermann-step-urban-client PRIVATE hakoniwa-core::shakoc)
        add_test(NAME urban-ackermann-step-service-repeatability
            COMMAND bash
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/test_ackermann_step_service.bash
                ${CMAKE_CURRENT_BINARY_DIR}
                ${HAKONIWA_FOUNDATION_PREFIX}
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration
                ${CMAKE_CURRENT_SOURCE_DIR})
        set_tests_properties(urban-ackermann-step-service-repeatability PROPERTIES
            TIMEOUT 60 LABELS integration)
        add_test(NAME urban-ackermann-step-service-two-repeatability
            COMMAND bash
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/test_ackermann_step_service.bash
                ${CMAKE_CURRENT_BINARY_DIR}
                ${HAKONIWA_FOUNDATION_PREFIX}
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration
                ${CMAKE_CURRENT_SOURCE_DIR} two)
        set_tests_properties(urban-ackermann-step-service-two-repeatability PROPERTIES
            TIMEOUT 60 LABELS integration)
        add_executable(hako-ackermann-step-startup-client
            ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/ackermann_step_startup_client.cpp
            ${HAKO_RUNTIME_HAKONIWA_ASSET_DRIVER_SOURCES})
        target_compile_features(hako-ackermann-step-startup-client PRIVATE cxx_std_20)
        target_include_directories(hako-ackermann-step-startup-client PRIVATE
            ${HAKO_RUNTIME_SRC_DIR} ${HAKONIWA_PDU_REGISTRY_ROOT}/pdu/types)
        target_link_libraries(hako-ackermann-step-startup-client PRIVATE hakoniwa-core::assets)
        add_test(NAME urban-ackermann-step-service-startup
            COMMAND bash
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/test_ackermann_step_service.bash
                ${CMAKE_CURRENT_BINARY_DIR}
                ${HAKONIWA_FOUNDATION_PREFIX}
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration
                ${CMAKE_CURRENT_SOURCE_DIR} startup)
        set_tests_properties(urban-ackermann-step-service-startup PROPERTIES
            TIMEOUT 60 LABELS integration)

        add_test(NAME urban-ackermann-pdu-only-repeatability
            COMMAND "${HAKONIWA_FOUNDATION_PREFIX}/python/bin/python3"
                "${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/ackermann_pdu_urban.py"
                "${CMAKE_CURRENT_BINARY_DIR}"
                "${HAKONIWA_FOUNDATION_PREFIX}"
                "${CMAKE_CURRENT_SOURCE_DIR}")
        set_tests_properties(urban-ackermann-pdu-only-repeatability PROPERTIES
            TIMEOUT 60 LABELS integration)

        # Linking accepts either form, but the Python model compiler needs a file.
        if(TARGET "${HAKO_MUJOCO_LIBRARY}")
            set(HAKO_MUJOCO_LIBRARY_FILE "$<TARGET_FILE:${HAKO_MUJOCO_LIBRARY}>")
        elseif(IS_ABSOLUTE "${HAKO_MUJOCO_LIBRARY}")
            set(HAKO_MUJOCO_LIBRARY_FILE "${HAKO_MUJOCO_LIBRARY}")
        else()
            find_library(HAKO_MUJOCO_LIBRARY_FILE
                NAMES "${HAKO_MUJOCO_LIBRARY}"
                PATHS "${HAKO_MUJOCO_LIB_DIR}"
                NO_DEFAULT_PATH NO_CACHE REQUIRED)
        endif()
        add_test(NAME urban-person-step-service-mixed-repeatability
            COMMAND ${HAKONIWA_FOUNDATION_PREFIX}/python/bin/python3
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/person_step_urban.py
                ${CMAKE_CURRENT_BINARY_DIR}
                ${HAKONIWA_FOUNDATION_PREFIX}
                ${CMAKE_CURRENT_SOURCE_DIR}
                "${HAKO_MUJOCO_LIBRARY_FILE}")
        set_tests_properties(urban-person-step-service-mixed-repeatability PROPERTIES
            TIMEOUT 120 LABELS integration)
        add_test(NAME urban-service-manifest-contract
            COMMAND ${HAKONIWA_FOUNDATION_PREFIX}/python/bin/python3
                ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/integration/person_step_urban.py
                ${CMAKE_CURRENT_BINARY_DIR}
                ${HAKONIWA_FOUNDATION_PREFIX}
                ${CMAKE_CURRENT_SOURCE_DIR}
                "${HAKO_MUJOCO_LIBRARY_FILE}" --contract)
        set_tests_properties(urban-service-manifest-contract PROPERTIES
            TIMEOUT 90 LABELS integration)
        set_tests_properties(
            hako-person-step-service-integration
            hako-ackermann-step-service-integration
            hako-ackermann-step-service-two-integration
            urban-ackermann-step-service-repeatability
            urban-ackermann-step-service-two-repeatability
            urban-person-step-service-mixed-repeatability
            PROPERTIES ENVIRONMENT
                "HAKO_GOLDEN_COMPILER=${CMAKE_CXX_COMPILER_ID} ${CMAKE_CXX_COMPILER_VERSION}")
    endif()
    # Stage B0 of robot-runtime docs/design-async-rpc.md: two rates.
    add_executable(hako-runtime-two-rates-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_runtime_two_rates.cpp
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES})
    target_compile_features(hako-runtime-two-rates-test PRIVATE cxx_std_20)
    target_include_directories(hako-runtime-two-rates-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR})
    add_test(NAME hako-runtime-two-rates-contract
        COMMAND hako-runtime-two-rates-test)

    add_executable(hako-async-service-zero-step-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_async_service_zero_step.cpp
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
        ${HAKO_RUNTIME_HOLD_CONTROLLER_SOURCES}
        ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES})
    target_compile_features(hako-async-service-zero-step-test PRIVATE cxx_std_20)
    target_include_directories(hako-async-service-zero-step-test PRIVATE
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR})
    add_test(NAME hako-async-service-zero-step-contract
        COMMAND hako-async-service-zero-step-test)

    # Stage 2b (robot-runtime notes 2026-11-27): one robot owns several services.
    add_executable(hako-robot-services-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_robot_services.cpp
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
        ${HAKO_RUNTIME_HOLD_CONTROLLER_SOURCES}
        ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES})
    target_compile_features(hako-robot-services-test PRIVATE cxx_std_20)
    target_include_directories(hako-robot-services-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR}
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests)
    add_test(NAME hako-robot-services-contract
        COMMAND hako-robot-services-test)

    # Stage 2c-0 (robot-runtime notes 2026-11-27): Plant operations beside the commands.
    add_executable(hako-plant-operations-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_plant_operations.cpp
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
        ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES})
    target_compile_features(hako-plant-operations-test PRIVATE cxx_std_20)
    target_include_directories(hako-plant-operations-test PRIVATE
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR})
    add_test(NAME hako-plant-operations-contract
        COMMAND hako-plant-operations-test)

    add_executable(hako-async-service-lockstep-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_async_service_lockstep.cpp
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
        ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES}
        ${HAKO_RUNTIME_LOCKSTEP_GATE_SOURCES})
    target_compile_features(hako-async-service-lockstep-test PRIVATE cxx_std_20)
    target_compile_definitions(hako-async-service-lockstep-test PRIVATE
        ${HAKO_RUNTIME_LOCKSTEP_DEFINE}=1)
    target_include_directories(hako-async-service-lockstep-test PRIVATE
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests
        ${HAKO_RUNTIME_INCLUDE_DIR} ${HAKO_RUNTIME_SRC_DIR})
    add_test(NAME hako-async-service-lockstep-contract
        COMMAND hako-async-service-lockstep-test)

    add_executable(hako-async-service-lockstep-disabled-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_async_service_lockstep.cpp
        ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES})
    target_compile_features(hako-async-service-lockstep-disabled-test PRIVATE cxx_std_20)
    target_include_directories(hako-async-service-lockstep-disabled-test PRIVATE
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests
        ${HAKO_RUNTIME_INCLUDE_DIR} ${HAKO_RUNTIME_SRC_DIR})
    add_test(NAME hako-async-service-lockstep-disabled-contract
        COMMAND hako-async-service-lockstep-disabled-test)

    add_executable(hako-async-service-lockstep-runner-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_hakoniwa_runner_async_service_lockstep.cpp
        ${HAKO_RUNTIME_MUJOCO_PLANT_SOURCES}
        ${HAKO_RUNTIME_HAKONIWA_ASSET_DRIVER_SOURCES}
        ${HAKO_RUNTIME_HAKONIWA_RUNNER_SOURCES}
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
        ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES}
        ${HAKO_RUNTIME_LOCKSTEP_GATE_SOURCES})
    target_compile_features(hako-async-service-lockstep-runner-test PRIVATE cxx_std_20)
    target_compile_definitions(hako-async-service-lockstep-runner-test PRIVATE
        ${HAKO_RUNTIME_LOCKSTEP_DEFINE}=1)
    target_include_directories(hako-async-service-lockstep-runner-test PRIVATE
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests
        ${HAKO_RUNTIME_INCLUDE_DIR}
        ${HAKO_RUNTIME_SRC_DIR}
        ${HAKO_MUJOCO_ROOT}/src
        ${HAKO_MUJOCO_ROOT}/include
        ${HAKO_RUNTIME_FOUNDATION_INCLUDE_DIR}
        ${HAKO_RUNTIME_FOUNDATION_HAKONIWA_INCLUDE_DIR})
    target_include_directories(hako-async-service-lockstep-runner-test SYSTEM PRIVATE
        ${HAKO_MUJOCO_INCLUDE}
        ${HAKO_MUJOCO_ROOT}/thirdparty/nolman/single_include)
    if(HAKO_MUJOCO_LIB_DIR)
        target_link_directories(hako-async-service-lockstep-runner-test PRIVATE
            ${HAKO_MUJOCO_LIB_DIR})
    endif()
    target_link_libraries(hako-async-service-lockstep-runner-test PRIVATE
        mujoco-common
        ${HAKO_MUJOCO_LIBRARY}
        hakoniwa-core::assets
        hakoniwa-core::conductor
        ${HAKO_PDU_ENDPOINT_LIBRARY})
    add_test(NAME hako-async-service-lockstep-runner-contract
        COMMAND hako-async-service-lockstep-runner-test)
    set_tests_properties(hako-async-service-lockstep-runner-contract PROPERTIES TIMEOUT 10)

    add_executable(hako-ackermann-step-service-test
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests/test_ackermann_step_service.cpp
        ${HAKO_RUNTIME_ACKERMANN_STEP_READER_SOURCES}
        ${HAKO_RUNTIME_ACTUATOR_LOOP_SOURCES}
        ${HAKO_RUNTIME_ASYNC_PIPELINE_SOURCES}
        ${HAKO_RUNTIME_LOCKSTEP_GATE_SOURCES})
    hako_add_robot_plugins(hako-ackermann-step-service-test)
    target_compile_features(hako-ackermann-step-service-test PRIVATE cxx_std_20)
    target_compile_definitions(hako-ackermann-step-service-test PRIVATE
        ${HAKO_RUNTIME_LOCKSTEP_DEFINE}=1)
    target_include_directories(hako-ackermann-step-service-test PRIVATE
        ${HAKONIWA_ROBOT_RUNTIME_ROOT}/tests
        ${HAKO_RUNTIME_INCLUDE_DIR} ${HAKO_RUNTIME_SRC_DIR}
        ${HAKONIWA_PDU_REGISTRY_ROOT}/pdu/types ${HAKO_PDU_TYPES_INCLUDE})
    target_link_libraries(hako-ackermann-step-service-test PRIVATE hakoniwa-core::assets)
    add_test(NAME hako-ackermann-step-service-contract
        COMMAND hako-ackermann-step-service-test)
    add_test(NAME hako-mirror-runtime-contract
        COMMAND hako-mirror-runtime-test)
    add_test(NAME hako-mirror-mujoco-plant-contract
        COMMAND hako-mirror-mujoco-plant-test)
    add_test(NAME hako-mirror-configuration-contract
        COMMAND hako-mirror-configuration-test)
    add_test(NAME hako-geom-friction-runtime-contract
        COMMAND hako-geom-friction-runtime-test)
    add_test(NAME hako-geom-friction-mujoco-plant-contract
        COMMAND hako-geom-friction-mujoco-plant-test)
    add_test(NAME hako-geom-friction-configuration-contract
        COMMAND hako-geom-friction-configuration-test)
    add_test(NAME urban-car-control-mode-contract
        COMMAND
            "${HAKONIWA_FOUNDATION_PREFIX}/python/bin/python3"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_control_modes.py")
    set_tests_properties(urban-car-control-mode-contract PROPERTIES
        ENVIRONMENT
            "PYTHONPATH=${CMAKE_CURRENT_SOURCE_DIR}/tools;HAKONIWA_WORKSPACE_ACTIVE=1;HAKONIWA_WORKSPACE_ROOT=${CMAKE_CURRENT_SOURCE_DIR}/../hakoniwa-business-pack;HAKONIWA_WORK_DIR=${CMAKE_CURRENT_SOURCE_DIR}/../hakoniwa-business-pack/work")
    add_test(NAME urban-car-scenario-contract
        COMMAND
            "${HAKONIWA_FOUNDATION_PREFIX}/python/bin/python3"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_scenario_executor.py")
    add_test(NAME urban-golf-cart-demo-scenario-contract
        COMMAND
            "${HAKONIWA_FOUNDATION_PREFIX}/python/bin/python3"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/test_car_route_scenario.py")
endif()
