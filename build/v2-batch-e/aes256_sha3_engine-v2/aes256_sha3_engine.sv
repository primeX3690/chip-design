// AES-256 block encryption and SHA3-256 absorb/finalize. SHA3 bytes in sha_block
// are little-endian by byte index; AES key, plaintext and ciphertext are big-endian.
module aes256_sha3_engine (
    input wire clk, rst, start, mode_sha3,
    input wire [255:0] aes_key,
    input wire [127:0] aes_plaintext,
    input wire sha_init, sha_last,
    input wire [7:0] sha_bytes,
    input wire [1087:0] sha_block,
    output reg busy, done, invalid,
    output reg [127:0] aes_ciphertext,
    output reg [255:0] sha_digest
);
    reg mode, finish_hash, extra_padding;
    reg [4:0] step;
    reg [7:0] rcon;
    reg [127:0] aes_state;
    reg [255:0] key_state;
    reg [1599:0] sponge;
    localparam [1087:0] EMPTY_PAD = {8'h80, 1072'b0, 8'h06};
    reg [1087:0] absorb;
    integer b;
    always @* begin
        absorb = 0;
        for (b=0; b<136; b=b+1) begin
            if (b < sha_bytes) absorb[8*b+:8] = sha_block[8*b+:8];
            else if (sha_last && b == sha_bytes) absorb[8*b+:8] = 8'h06;
        end
        if (sha_last && sha_bytes < 136) absorb[1087:1080] = absorb[1087:1080] ^ 8'h80;
    end

    wire [255:0] expanded;
    wire [127:0] round_key = step[0] ? key_state[127:0] : expanded[255:128];
    wire [127:0] aes_next;
    wire [1599:0] sha_next;
    wire [255:0] digest;
    aes256_key_pair schedule(key_state, rcon, expanded);
    aes256_round round_aes(aes_state, round_key, step == 14, aes_next);
    sha3_round round_sha(sponge, step, sha_next);
    genvar byte_number;
    generate for (byte_number=0; byte_number<32; byte_number=byte_number+1) begin : bytes
        assign digest[255-8*byte_number-:8] = sha_next[8*byte_number+:8];
    end endgenerate

    always @(posedge clk) begin
        if (rst) begin
            busy<=0; done<=0; invalid<=0; mode<=0; finish_hash<=0; extra_padding<=0;
            step<=0; rcon<=0; aes_state<=0; key_state<=0; sponge<=0; aes_ciphertext<=0; sha_digest<=0;
        end else begin
            done<=0;
            invalid<=0;
            if (start && !busy) begin
                if (mode_sha3 && (sha_bytes > 136 || (!sha_last && sha_bytes != 136))) invalid<=1;
                else begin
                    busy<=1;
                    mode<=mode_sha3;
                    if (mode_sha3) begin
                        sponge<=(sha_init ? 1600'b0 : sponge) ^ {512'b0, absorb};
                        step<=0; finish_hash<=sha_last; extra_padding<=sha_last && sha_bytes == 136;
                    end else begin
                        aes_state<=aes_plaintext ^ aes_key[255:128];
                        key_state<=aes_key; rcon<=8'h01; step<=1;
                    end
                end
            end else if (busy && mode) begin
                sponge<=sha_next;
                step<=step+1'b1;
                if (step == 23) begin
                    if (extra_padding) begin sponge<=sha_next ^ {512'b0, EMPTY_PAD}; step<=0; extra_padding<=0; end
                    else begin
                        if (finish_hash) sha_digest<=digest;
                        done<=1; busy<=0;
                    end
                end
            end else if (busy) begin
                aes_state<=aes_next;
                step<=step+1'b1;
                if (!step[0]) begin
                    key_state<=expanded;
                    rcon<={rcon[6:0],1'b0} ^ (rcon[7] ? 8'h1b : 8'h00);
                end
                if (step == 14) begin aes_ciphertext<=aes_next; done<=1; busy<=0; end
            end
        end
    end
endmodule

module aes256_key_pair(input wire [255:0] key, input wire [7:0] rc, output wire [255:0] next_key);
    wire [31:0] a=key[255:224], b=key[223:192], c=key[191:160], d=key[159:128];
    wire [31:0] e=key[127:96], f=key[95:64], g=key[63:32], h=key[31:0];
    wire [31:0] rot={h[23:0],h[31:24]};
    wire [31:0] t, u;
    wire [31:0] a1=a^t^{rc,24'b0}, b1=b^a1, c1=c^b1, d1=d^c1;
    wire [31:0] e1=e^u, f1=f^e1, g1=g^f1, h1=h^g1;
    genvar i;
    generate for (i=0; i<4; i=i+1) begin : substitute
        aes256_sbox rot_sub(rot[8*i+:8],t[8*i+:8]);
        aes256_sbox sub_word(d1[8*i+:8],u[8*i+:8]);
    end endgenerate
    assign next_key={a1,b1,c1,d1,e1,f1,g1,h1};
endmodule

module aes256_round(input wire [127:0] block, input wire [127:0] key,
                    input wire last, output wire [127:0] next_block);
    wire [127:0] shifted, mixed;
    function automatic [7:0] xtime;
        input [7:0] x;
        begin xtime={x[6:0],1'b0} ^ (x[7] ? 8'h1b : 8'h00); end
    endfunction
    genvar col, row;
    generate for (col=0; col<4; col=col+1) begin : column
        for (row=0; row<4; row=row+1) begin : rows
            aes256_sbox sub_byte(block[127-8*(4*((col+row)%4)+row)-:8], shifted[127-8*(4*col+row)-:8]);
        end
        wire [7:0] a=shifted[127-32*col-:8], b=shifted[119-32*col-:8];
        wire [7:0] c=shifted[111-32*col-:8], d=shifted[103-32*col-:8];
        wire [7:0] all_bytes=a^b^c^d;
        assign mixed[127-32*col-:32]={a^all_bytes^xtime(a^b), b^all_bytes^xtime(b^c),
                                      c^all_bytes^xtime(c^d), d^all_bytes^xtime(d^a)};
    end endgenerate
    assign next_block=(last ? shifted : mixed)^key;
endmodule

module sha3_chi_slice(input wire [4:0] a, output wire [4:0] b);
    assign b[0]=a[0]^(~a[1]&a[2]);
    assign b[1]=a[1]^(~a[2]&a[3]);
    assign b[2]=a[2]^(~a[3]&a[4]);
    assign b[3]=a[3]^(~a[4]&a[0]);
    assign b[4]=a[4]^(~a[0]&a[1]);
endmodule

module sha3_round(input wire [1599:0] a, input wire [4:0] round_number, output wire [1599:0] o);
    wire [63:0] parity [0:4];
    wire [63:0] rotated [0:24];
    wire [1599:0] chi;
    function automatic integer offset;
        input integer i;
        begin case (i)
            0:offset=0; 1:offset=1; 2:offset=62; 3:offset=28; 4:offset=27;
            5:offset=36; 6:offset=44; 7:offset=6; 8:offset=55; 9:offset=20;
            10:offset=3; 11:offset=10; 12:offset=43; 13:offset=25; 14:offset=39;
            15:offset=41; 16:offset=45; 17:offset=15; 18:offset=21; 19:offset=8;
            20:offset=18; 21:offset=2; 22:offset=61; 23:offset=56; default:offset=14;
        endcase end
    endfunction
    function automatic [63:0] constant;
        input [4:0] i;
        begin case (i)
            0:constant=64'h0000000000000001; 1:constant=64'h0000000000008082;
            2:constant=64'h800000000000808a; 3:constant=64'h8000000080008000;
            4:constant=64'h000000000000808b; 5:constant=64'h0000000080000001;
            6:constant=64'h8000000080008081; 7:constant=64'h8000000000008009;
            8:constant=64'h000000000000008a; 9:constant=64'h0000000000000088;
            10:constant=64'h0000000080008009; 11:constant=64'h000000008000000a;
            12:constant=64'h000000008000808b; 13:constant=64'h800000000000008b;
            14:constant=64'h8000000000008089; 15:constant=64'h8000000000008003;
            16:constant=64'h8000000000008002; 17:constant=64'h8000000000000080;
            18:constant=64'h000000000000800a; 19:constant=64'h800000008000000a;
            20:constant=64'h8000000080008081; 21:constant=64'h8000000000008080;
            22:constant=64'h0000000080000001; 23:constant=64'h8000000080008008;
            default:constant=0;
        endcase end
    endfunction
    genvar x, y, bit_number;
    generate for (x=0; x<5; x=x+1) begin : cols
        assign parity[x] = a[64*x+:64] ^ a[64*(x+5)+:64] ^ a[64*(x+10)+:64]
                           ^ a[64*(x+15)+:64] ^ a[64*(x+20)+:64];
        wire [63:0] right = parity[(x+1)%5];
        wire [63:0] theta = parity[(x+4)%5] ^ {right[62:0], right[63]};
        for (y=0; y<5; y=y+1) begin : rows
            localparam integer SHIFT = offset(x+5*y);
            wire [63:0] lane = a[64*(x+5*y)+:64] ^ theta;
            assign rotated[y+5*((2*x+3*y)%5)] = (lane << SHIFT) | (lane >> (64-SHIFT));
        end
    end
    for (y=0; y<5; y=y+1) begin : chi_row
        for (bit_number=0; bit_number<64; bit_number=bit_number+1) begin : chi_bit
            wire [4:0] p, q;
            for (x=0; x<5; x=x+1) begin : chi_lane
                assign p[x]=rotated[x+5*y][bit_number];
                assign chi[64*(x+5*y)+bit_number]=q[x];
            end
            sha3_chi_slice s(p,q);
        end
    end endgenerate
    assign o={chi[1599:64], chi[63:0]^constant(round_number)};
endmodule

module aes256_sbox(input wire [7:0] data_in, output reg [7:0] data_out);
    always @* begin
      case (data_in)
        8'h00: data_out = 8'h63;
        8'h01: data_out = 8'h7c;
        8'h02: data_out = 8'h77;
        8'h03: data_out = 8'h7b;
        8'h04: data_out = 8'hf2;
        8'h05: data_out = 8'h6b;
        8'h06: data_out = 8'h6f;
        8'h07: data_out = 8'hc5;
        8'h08: data_out = 8'h30;
        8'h09: data_out = 8'h01;
        8'h0a: data_out = 8'h67;
        8'h0b: data_out = 8'h2b;
        8'h0c: data_out = 8'hfe;
        8'h0d: data_out = 8'hd7;
        8'h0e: data_out = 8'hab;
        8'h0f: data_out = 8'h76;
        8'h10: data_out = 8'hca;
        8'h11: data_out = 8'h82;
        8'h12: data_out = 8'hc9;
        8'h13: data_out = 8'h7d;
        8'h14: data_out = 8'hfa;
        8'h15: data_out = 8'h59;
        8'h16: data_out = 8'h47;
        8'h17: data_out = 8'hf0;
        8'h18: data_out = 8'had;
        8'h19: data_out = 8'hd4;
        8'h1a: data_out = 8'ha2;
        8'h1b: data_out = 8'haf;
        8'h1c: data_out = 8'h9c;
        8'h1d: data_out = 8'ha4;
        8'h1e: data_out = 8'h72;
        8'h1f: data_out = 8'hc0;
        8'h20: data_out = 8'hb7;
        8'h21: data_out = 8'hfd;
        8'h22: data_out = 8'h93;
        8'h23: data_out = 8'h26;
        8'h24: data_out = 8'h36;
        8'h25: data_out = 8'h3f;
        8'h26: data_out = 8'hf7;
        8'h27: data_out = 8'hcc;
        8'h28: data_out = 8'h34;
        8'h29: data_out = 8'ha5;
        8'h2a: data_out = 8'he5;
        8'h2b: data_out = 8'hf1;
        8'h2c: data_out = 8'h71;
        8'h2d: data_out = 8'hd8;
        8'h2e: data_out = 8'h31;
        8'h2f: data_out = 8'h15;
        8'h30: data_out = 8'h04;
        8'h31: data_out = 8'hc7;
        8'h32: data_out = 8'h23;
        8'h33: data_out = 8'hc3;
        8'h34: data_out = 8'h18;
        8'h35: data_out = 8'h96;
        8'h36: data_out = 8'h05;
        8'h37: data_out = 8'h9a;
        8'h38: data_out = 8'h07;
        8'h39: data_out = 8'h12;
        8'h3a: data_out = 8'h80;
        8'h3b: data_out = 8'he2;
        8'h3c: data_out = 8'heb;
        8'h3d: data_out = 8'h27;
        8'h3e: data_out = 8'hb2;
        8'h3f: data_out = 8'h75;
        8'h40: data_out = 8'h09;
        8'h41: data_out = 8'h83;
        8'h42: data_out = 8'h2c;
        8'h43: data_out = 8'h1a;
        8'h44: data_out = 8'h1b;
        8'h45: data_out = 8'h6e;
        8'h46: data_out = 8'h5a;
        8'h47: data_out = 8'ha0;
        8'h48: data_out = 8'h52;
        8'h49: data_out = 8'h3b;
        8'h4a: data_out = 8'hd6;
        8'h4b: data_out = 8'hb3;
        8'h4c: data_out = 8'h29;
        8'h4d: data_out = 8'he3;
        8'h4e: data_out = 8'h2f;
        8'h4f: data_out = 8'h84;
        8'h50: data_out = 8'h53;
        8'h51: data_out = 8'hd1;
        8'h52: data_out = 8'h00;
        8'h53: data_out = 8'hed;
        8'h54: data_out = 8'h20;
        8'h55: data_out = 8'hfc;
        8'h56: data_out = 8'hb1;
        8'h57: data_out = 8'h5b;
        8'h58: data_out = 8'h6a;
        8'h59: data_out = 8'hcb;
        8'h5a: data_out = 8'hbe;
        8'h5b: data_out = 8'h39;
        8'h5c: data_out = 8'h4a;
        8'h5d: data_out = 8'h4c;
        8'h5e: data_out = 8'h58;
        8'h5f: data_out = 8'hcf;
        8'h60: data_out = 8'hd0;
        8'h61: data_out = 8'hef;
        8'h62: data_out = 8'haa;
        8'h63: data_out = 8'hfb;
        8'h64: data_out = 8'h43;
        8'h65: data_out = 8'h4d;
        8'h66: data_out = 8'h33;
        8'h67: data_out = 8'h85;
        8'h68: data_out = 8'h45;
        8'h69: data_out = 8'hf9;
        8'h6a: data_out = 8'h02;
        8'h6b: data_out = 8'h7f;
        8'h6c: data_out = 8'h50;
        8'h6d: data_out = 8'h3c;
        8'h6e: data_out = 8'h9f;
        8'h6f: data_out = 8'ha8;
        8'h70: data_out = 8'h51;
        8'h71: data_out = 8'ha3;
        8'h72: data_out = 8'h40;
        8'h73: data_out = 8'h8f;
        8'h74: data_out = 8'h92;
        8'h75: data_out = 8'h9d;
        8'h76: data_out = 8'h38;
        8'h77: data_out = 8'hf5;
        8'h78: data_out = 8'hbc;
        8'h79: data_out = 8'hb6;
        8'h7a: data_out = 8'hda;
        8'h7b: data_out = 8'h21;
        8'h7c: data_out = 8'h10;
        8'h7d: data_out = 8'hff;
        8'h7e: data_out = 8'hf3;
        8'h7f: data_out = 8'hd2;
        8'h80: data_out = 8'hcd;
        8'h81: data_out = 8'h0c;
        8'h82: data_out = 8'h13;
        8'h83: data_out = 8'hec;
        8'h84: data_out = 8'h5f;
        8'h85: data_out = 8'h97;
        8'h86: data_out = 8'h44;
        8'h87: data_out = 8'h17;
        8'h88: data_out = 8'hc4;
        8'h89: data_out = 8'ha7;
        8'h8a: data_out = 8'h7e;
        8'h8b: data_out = 8'h3d;
        8'h8c: data_out = 8'h64;
        8'h8d: data_out = 8'h5d;
        8'h8e: data_out = 8'h19;
        8'h8f: data_out = 8'h73;
        8'h90: data_out = 8'h60;
        8'h91: data_out = 8'h81;
        8'h92: data_out = 8'h4f;
        8'h93: data_out = 8'hdc;
        8'h94: data_out = 8'h22;
        8'h95: data_out = 8'h2a;
        8'h96: data_out = 8'h90;
        8'h97: data_out = 8'h88;
        8'h98: data_out = 8'h46;
        8'h99: data_out = 8'hee;
        8'h9a: data_out = 8'hb8;
        8'h9b: data_out = 8'h14;
        8'h9c: data_out = 8'hde;
        8'h9d: data_out = 8'h5e;
        8'h9e: data_out = 8'h0b;
        8'h9f: data_out = 8'hdb;
        8'ha0: data_out = 8'he0;
        8'ha1: data_out = 8'h32;
        8'ha2: data_out = 8'h3a;
        8'ha3: data_out = 8'h0a;
        8'ha4: data_out = 8'h49;
        8'ha5: data_out = 8'h06;
        8'ha6: data_out = 8'h24;
        8'ha7: data_out = 8'h5c;
        8'ha8: data_out = 8'hc2;
        8'ha9: data_out = 8'hd3;
        8'haa: data_out = 8'hac;
        8'hab: data_out = 8'h62;
        8'hac: data_out = 8'h91;
        8'had: data_out = 8'h95;
        8'hae: data_out = 8'he4;
        8'haf: data_out = 8'h79;
        8'hb0: data_out = 8'he7;
        8'hb1: data_out = 8'hc8;
        8'hb2: data_out = 8'h37;
        8'hb3: data_out = 8'h6d;
        8'hb4: data_out = 8'h8d;
        8'hb5: data_out = 8'hd5;
        8'hb6: data_out = 8'h4e;
        8'hb7: data_out = 8'ha9;
        8'hb8: data_out = 8'h6c;
        8'hb9: data_out = 8'h56;
        8'hba: data_out = 8'hf4;
        8'hbb: data_out = 8'hea;
        8'hbc: data_out = 8'h65;
        8'hbd: data_out = 8'h7a;
        8'hbe: data_out = 8'hae;
        8'hbf: data_out = 8'h08;
        8'hc0: data_out = 8'hba;
        8'hc1: data_out = 8'h78;
        8'hc2: data_out = 8'h25;
        8'hc3: data_out = 8'h2e;
        8'hc4: data_out = 8'h1c;
        8'hc5: data_out = 8'ha6;
        8'hc6: data_out = 8'hb4;
        8'hc7: data_out = 8'hc6;
        8'hc8: data_out = 8'he8;
        8'hc9: data_out = 8'hdd;
        8'hca: data_out = 8'h74;
        8'hcb: data_out = 8'h1f;
        8'hcc: data_out = 8'h4b;
        8'hcd: data_out = 8'hbd;
        8'hce: data_out = 8'h8b;
        8'hcf: data_out = 8'h8a;
        8'hd0: data_out = 8'h70;
        8'hd1: data_out = 8'h3e;
        8'hd2: data_out = 8'hb5;
        8'hd3: data_out = 8'h66;
        8'hd4: data_out = 8'h48;
        8'hd5: data_out = 8'h03;
        8'hd6: data_out = 8'hf6;
        8'hd7: data_out = 8'h0e;
        8'hd8: data_out = 8'h61;
        8'hd9: data_out = 8'h35;
        8'hda: data_out = 8'h57;
        8'hdb: data_out = 8'hb9;
        8'hdc: data_out = 8'h86;
        8'hdd: data_out = 8'hc1;
        8'hde: data_out = 8'h1d;
        8'hdf: data_out = 8'h9e;
        8'he0: data_out = 8'he1;
        8'he1: data_out = 8'hf8;
        8'he2: data_out = 8'h98;
        8'he3: data_out = 8'h11;
        8'he4: data_out = 8'h69;
        8'he5: data_out = 8'hd9;
        8'he6: data_out = 8'h8e;
        8'he7: data_out = 8'h94;
        8'he8: data_out = 8'h9b;
        8'he9: data_out = 8'h1e;
        8'hea: data_out = 8'h87;
        8'heb: data_out = 8'he9;
        8'hec: data_out = 8'hce;
        8'hed: data_out = 8'h55;
        8'hee: data_out = 8'h28;
        8'hef: data_out = 8'hdf;
        8'hf0: data_out = 8'h8c;
        8'hf1: data_out = 8'ha1;
        8'hf2: data_out = 8'h89;
        8'hf3: data_out = 8'h0d;
        8'hf4: data_out = 8'hbf;
        8'hf5: data_out = 8'he6;
        8'hf6: data_out = 8'h42;
        8'hf7: data_out = 8'h68;
        8'hf8: data_out = 8'h41;
        8'hf9: data_out = 8'h99;
        8'hfa: data_out = 8'h2d;
        8'hfb: data_out = 8'h0f;
        8'hfc: data_out = 8'hb0;
        8'hfd: data_out = 8'h54;
        8'hfe: data_out = 8'hbb;
        8'hff: data_out = 8'h16;
        default: data_out = 8'h00;
      endcase
    end
endmodule
