module ds1n31 (input wire [5:0] a, input wire [5:0] b, input wire [5:0] c, output wire [5:0] y);
    assign y = ((a ^ b) + c);
endmodule
