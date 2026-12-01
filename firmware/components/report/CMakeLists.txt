idf_component_register(
    SRCS
        "report.c"
    INCLUDE_DIRS
        "include"
    REQUIRES
        freertos log sense esp_driver_uart vfs sniff
)
