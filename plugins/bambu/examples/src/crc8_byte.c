#include "crc8.h"

/* CRC-8/ATM, polynomial 0x07, MSB first; update one octet. */
unsigned char crc8_byte(unsigned char crc, unsigned char data) {
    unsigned char value = crc ^ data;
    for (unsigned bit = 0; bit < 8; ++bit) {
        value = (unsigned char)((value << 1) ^ ((value & 0x80u) ? CRC8_POLYNOMIAL : 0));
    }
    return value;
}
