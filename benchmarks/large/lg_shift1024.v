module lg_shift1024(input [1023:0] x, input [9:0] s, output [1023:0] y); assign y = x << s; endmodule
