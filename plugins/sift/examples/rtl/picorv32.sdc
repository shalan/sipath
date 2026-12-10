# picorv32 at 24 ns (the clock difetto's picorv32 example uses)
create_clock -name clk -period 24.0 [get_ports clk]
set_clock_uncertainty 0.25 [get_clocks clk]
set_input_delay 4.8 -clock clk [all_inputs -no_clocks]
set_output_delay 4.8 -clock clk [all_outputs]
