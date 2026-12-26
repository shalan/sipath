create_clock -name clk -period 25.0 [get_ports clk]
set_clock_uncertainty 0.2 [get_clocks clk]
set_input_delay 5.0 -clock clk [get_ports {en write addr[*] wdata[*]}]
set_output_delay 5.0 -clock clk [get_ports {rdata[*]}]
