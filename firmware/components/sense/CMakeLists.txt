idf_component_register(
    SRCS
        "sense.c"
    INCLUDE_DIRS
        "include"
    REQUIRES
        freertos esp_wifi esp_timer log
)
