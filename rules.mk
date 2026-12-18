ifeq ($(KEYBOARD), planck/rev7)
MOUSEKEY_ENABLE = yes
endif

ifeq ($(KEYBOARD), chosfox/geonix_rev25/geonix40)
VIA_ENABLE = no
DYNAMIC_KEYMAP_ENABLE = yes
RAW_ENABLE = yes
RGB_MATRIX_CUSTOM_USER = yes
SRC += rex_notify.c
endif
