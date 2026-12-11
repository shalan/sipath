create_clock -name cfg -period 31.25 [get_ports CONF_CLK]
set_clock_uncertainty 0.10 [get_clocks cfg]
set_input_delay 1.0 -clock cfg [all_inputs -no_clocks]
set_output_delay 1.0 -clock cfg [all_outputs]
