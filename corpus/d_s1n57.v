module ds1n57 (input wire [19:0] x, output reg [4:0] y);
    always @* begin
        y = 5'd0;
        if (x[0]) y = 5'd0;
        else if (x[1]) y = 5'd1;
        else if (x[2]) y = 5'd2;
        else if (x[3]) y = 5'd3;
        else if (x[4]) y = 5'd4;
        else if (x[5]) y = 5'd5;
        else if (x[6]) y = 5'd6;
        else if (x[7]) y = 5'd7;
        else if (x[8]) y = 5'd8;
        else if (x[9]) y = 5'd9;
        else if (x[10]) y = 5'd10;
        else if (x[11]) y = 5'd11;
        else if (x[12]) y = 5'd12;
        else if (x[13]) y = 5'd13;
        else if (x[14]) y = 5'd14;
        else if (x[15]) y = 5'd15;
        else if (x[16]) y = 5'd16;
        else if (x[17]) y = 5'd17;
        else if (x[18]) y = 5'd18;
        else if (x[19]) y = 5'd19;
    end
endmodule
