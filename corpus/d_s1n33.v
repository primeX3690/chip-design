module ds1n33 (input wire [11:0] x, output wire p, output wire a);
    assign p = ^x;
    assign a = &x;
endmodule
