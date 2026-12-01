idf_component_register(
    SRCS
        "host.c"
    INCLUDE_DIRS
        "include"
    REQUIRES
        freertos esp_wifi esp_netif esp_event nvs_flash lwip log esp_driver_uart vfs
)
