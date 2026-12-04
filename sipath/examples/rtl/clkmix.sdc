# clkmix: the port clock and the ring oscillator's clock (on the mux output)
create_clock -name clk -period 10.0 [get_ports clk]
create_clock -name ring -period 4.0 [get_pins u_ring_mux/X]
set_clock_groups -asynchronous -group {clk} -group {ring}
set_clock_uncertainty 0.1 [all_clocks]
set_input_delay 1.0 -clock clk [get_ports {clk_en rst_n ring_en en d[*]}]
set_output_delay 1.0 -clock clk [get_ports {q[*] gq[*]}]
set_output_delay 1.0 -clock ring [get_ports {cq[*]}]
