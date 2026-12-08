module ds1n43 (input wire [7:0] a, input wire [7:0] b, input wire [7:0] c, input wire [7:0] d, output wire [7:0] y);
    assign y = (((a & b) & c) + d);
endmodule
