# Stage each DLL with a file dependency, independent of the executable link.
function(hako_stage_runtime_dlls stage_target output_dir)
    set(stamp_dir "${CMAKE_CURRENT_BINARY_DIR}/CMakeFiles/${stage_target}/${CMAKE_CFG_INTDIR}")
    set(outputs)
    foreach(source IN LISTS ARGN)
        get_filename_component(name "${source}" NAME)
        set(destination "${output_dir}/${name}")
        set(stamp "${stamp_dir}/${name}.stamp")
        # The stamp also forces the first synchronization of an existing build
        # tree, even if its old DLL has a newer timestamp than the source.
        add_custom_command(OUTPUT "${stamp}" "${destination}"
            COMMAND ${CMAKE_COMMAND} -E make_directory "${output_dir}" "${stamp_dir}"
            COMMAND ${CMAKE_COMMAND} -E copy_if_different "${source}" "${destination}"
            # copy_if_different alone leaves the destination older on touch-only updates.
            COMMAND ${CMAKE_COMMAND} -E touch "${destination}" "${stamp}"
            DEPENDS "${source}"
            COMMENT "Staging runtime DLL ${name}"
            VERBATIM)
        list(APPEND outputs "${stamp}" "${destination}")
    endforeach()
    add_custom_target(${stage_target} ALL DEPENDS ${outputs})
endfunction()
