// Muxes of permitted operations: INC, DEC, bitwise, shifts, move: must pass.
module muxed_ops (input wire [2:0] op, input wire [7:0] a, input wire [7:0] r,
                  output reg [7:0] y);
    wire [7:0] inc = a ^ {&a[6:0], &a[5:0], &a[4:0], &a[3:0],
                          &a[2:0], &a[1:0], a[0], 1'b1};
    wire [7:0] dec = a ^ {~|a[6:0], ~|a[5:0], ~|a[4:0], ~|a[3:0],
                          ~|a[2:0], ~|a[1:0], ~a[0], 1'b1};
    always @*
        case (op)
            3'd0:    y = inc;
            3'd1:    y = dec;
            3'd2:    y = a & r;
            3'd3:    y = a | r;
            3'd4:    y = a ^ r;
            3'd5:    y = {a[6:0], 1'b0};
            3'd6:    y = {1'b0, a[7:1]};
            default: y = r;
        endcase
endmodule
